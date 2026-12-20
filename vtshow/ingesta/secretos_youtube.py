"""Las credenciales de YouTube del canal: viven en `datos/secretos/youtube.yaml` (0600) y no salen de ahí.

    datos/secretos/youtube.yaml
        client_id: <id del cliente OAuth que crea el manager en Google Cloud>
        client_secret: <secreto de ese cliente OAuth>
        access_token: <token OAuth del canal>
        refresh_token: <token de refresco del canal>
        canal_id: <id del canal de YouTube>
        live_chat_id: <opcional: el chat en vivo; si falta, se busca la transmisión activa>

El cliente OAuth y la autorización del canal los crea el manager; los
secretos los escribe él, nunca van al chat, a un issue ni al repo. Ningún
valor se imprime: ni en logs, ni en alarmas, ni en errores. `ocultar()`
limpia cualquier texto que pudiera llevar uno. Al refrescar, Google NO rota
el `refresh_token` (salvo que lo revoquen): la respuesta trae solo un
`access_token` nuevo y el de refresco se conserva; el par vigente se guarda
en el mismo archivo, con modo 0600, antes de seguir.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

import httpx
import yaml

from ..cerebro.secretos import Llave, ocultar as _ocultar_llave
from .secretos import ErrorIrreparable, ErrorTwitch, SinCredenciales, avisos_de_permisos

__all__ = ["ARCHIVO", "URL_TOKEN", "CredencialesYT", "ErrorIrreparable", "ErrorTwitch",
           "SinCredenciales", "avisos_de_permisos", "cargar", "guardar", "ocultar",
           "refrescar", "ruta_secretos"]

ARCHIVO = "youtube.yaml"
URL_TOKEN = "https://oauth2.googleapis.com/token"
MARCA = "«secreto»"
_CAMPOS = ("client_id", "client_secret", "access_token", "refresh_token", "canal_id")


@dataclass
class CredencialesYT:
    client_id: str
    client_secret: Llave = field(repr=False)
    access_token: Llave = field(repr=False)
    refresh_token: Llave = field(repr=False)
    canal_id: str = ""
    live_chat_id: str = ""

    def valores(self) -> list[str]:
        return [self.client_secret.valor(), self.access_token.valor(), self.refresh_token.valor()]

    def encabezados(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access_token.valor()}"}


def ocultar(texto: str, cred: CredencialesYT | None = None) -> str:
    """Todo lo que sea (o parezca) un secreto de YouTube queda como «secreto»."""
    texto = texto or ""
    if cred is not None:
        for valor in cred.valores():
            if valor:
                texto = texto.replace(valor, MARCA)
    texto = _ocultar_llave(texto)
    return texto.replace("«key»", MARCA)


def ruta_secretos(datos: Path, entorno: Mapping[str, str] | None = None) -> Path:
    entorno = os.environ if entorno is None else entorno
    return Path(entorno.get("YOUTUBE_SECRETOS_FILE") or Path(datos) / "secretos" / ARCHIVO)


def cargar(ruta: Path) -> CredencialesYT:
    ruta = Path(ruta)
    if not ruta.is_file():
        raise SinCredenciales(f"faltan las credenciales de YouTube: ponlas en {ruta} (modo 0600) "
                              "con `client_id`, `client_secret`, `access_token`, `refresh_token` y "
                              "`canal_id`; el cliente OAuth y la autorización del canal los crea el "
                              "manager en Google Cloud y los secretos nunca van al chat ni al repo")
    try:
        contenido = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as e:
        raise SinCredenciales(f"no puedo leer {ruta}: {type(e).__name__}") from None
    if not isinstance(contenido, dict):
        raise SinCredenciales(f"{ruta} debe ser un YAML con los campos {list(_CAMPOS)}")
    faltan = [c for c in _CAMPOS if not str(contenido.get(c) or "").strip()]
    if faltan:
        raise SinCredenciales(f"a {ruta} le faltan campos: {faltan} (no pongas sus valores en el chat)")
    return CredencialesYT(client_id=str(contenido["client_id"]).strip(),
                          client_secret=Llave(str(contenido["client_secret"])),
                          access_token=Llave(str(contenido["access_token"])),
                          refresh_token=Llave(str(contenido["refresh_token"])),
                          canal_id=str(contenido["canal_id"]).strip(),
                          live_chat_id=str(contenido.get("live_chat_id") or "").strip())


def guardar(ruta: Path, cred: CredencialesYT) -> Path:
    """Escribe las credenciales (tras un refresco, el access_token cambia), solo para su dueño: 0600.

    Atómico: se escribe un temporal en la misma carpeta (0600 desde que nace),
    se vuelca con fsync y se sustituye con `replace`. Una caída a media
    escritura deja el archivo anterior intacto, no un refresh token a medias.
    """
    ruta = Path(ruta)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    datos = {"client_id": cred.client_id, "client_secret": cred.client_secret.valor(),
             "access_token": cred.access_token.valor(), "refresh_token": cred.refresh_token.valor(),
             "canal_id": cred.canal_id}
    if cred.live_chat_id:
        datos["live_chat_id"] = cred.live_chat_id
    tmp = ruta.with_name(ruta.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(yaml.safe_dump(datos, allow_unicode=True))
        f.flush()
        os.fsync(f.fileno())
    tmp.chmod(0o600)            # si el temporal ya existía con otro modo, queda 0600 antes de sustituir
    tmp.replace(ruta)
    ruta.chmod(0o600)
    return ruta


def refrescar(cred: CredencialesYT, ruta: Path, *, cliente: httpx.Client | None = None,
              url_token: str = URL_TOKEN) -> CredencialesYT:
    """Pide un token nuevo con el de refresco y guarda el par vigente. Nunca imprime ninguno.

    Google no rota el `refresh_token` al refrescar: si la respuesta trajera
    uno nuevo se usa, y si no, se conserva el actual. Se guarda ANTES de
    devolver las credenciales nuevas; si guardar falla, el error se dice sin
    valores y el servicio debe parar (el token viejo ya venció y el nuevo se
    perdería).
    """
    http = cliente or httpx.Client(timeout=30.0)
    try:
        r = http.post(url_token, data={"grant_type": "refresh_token",
                                       "refresh_token": cred.refresh_token.valor(),
                                       "client_id": cred.client_id,
                                       "client_secret": cred.client_secret.valor()})
    except httpx.HTTPError as e:
        raise ErrorTwitch(ocultar(f"sin red al refrescar el token de YouTube ({type(e).__name__})", cred)) from None
    if r.status_code != 200:
        raise ErrorTwitch(ocultar(f"Google rechazó el refresco del token (HTTP {r.status_code}); "
                                  "revisa las credenciales en el archivo de secretos", cred))
    try:
        datos = r.json()
        nuevas = CredencialesYT(client_id=cred.client_id, client_secret=cred.client_secret,
                                access_token=Llave(str(datos["access_token"])),
                                refresh_token=Llave(str(datos.get("refresh_token") or cred.refresh_token.valor())),
                                canal_id=cred.canal_id, live_chat_id=cred.live_chat_id)
    except (ValueError, KeyError, TypeError) as e:
        raise ErrorTwitch(ocultar(f"la respuesta del refresco de Google no trae el token ({type(e).__name__})",
                                  cred)) from None
    try:
        guardar(ruta, nuevas)
    except OSError as e:
        raise ErrorIrreparable(ocultar(
            f"no pude guardar el token nuevo de YouTube ({type(e).__name__}); el anterior ya "
            "venció y el nuevo se perdería: el servicio debe parar", cred)) from None
    return nuevas
