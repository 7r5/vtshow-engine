"""Las credenciales de Twitch del bot: viven en `datos/secretos/twitch.yaml` (0600) y no salen de ahí.

    datos/secretos/twitch.yaml
        client_id: <id de la aplicación que crea el manager en dev.twitch.tv>
        client_secret: <secreto de esa aplicación>
        access_token: <token OAuth del bot>
        refresh_token: <token de refresco del bot>
        broadcaster_id: <id numérico del canal>
        bot_id: <id numérico de la cuenta del bot>
        canal_access_token: <token OAuth del canal>      (opcional, ver abajo)
        canal_refresh_token: <token de refresco del canal>  (opcional, ver abajo)

Hay DOS OAuth distintos (review del PR #106): el del **bot** manda el chat y,
como moderador del canal, es el `moderator_user_id` de follows y AutoMod; el
del **canal** es el que Twitch exige para suscribir subs, regalos, resubs,
bits y canjes. Sin el par del canal el código arranca igual: esos tipos se
intentan, fallan por separado sin tumbar la sesión y quedan registrados como
pendientes de que el manager provea ese OAuth. Nunca se inventa un token.

La aplicación y la cuenta del bot las crea el manager; las contraseñas y los
secretos los escribe él, nunca van al chat, a un issue ni al repo. Ningún
valor se imprime: ni en logs, ni en alarmas, ni en errores. `ocultar()` limpia
cualquier texto que pudiera llevar uno (la respuesta de un 401 de Twitch trae
pedazos del encabezado). Al refrescar, Twitch rota el `refresh_token`: el
nuevo par se guarda en el mismo archivo, con modo 0600, antes de seguir.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

import httpx
import yaml

from ..cerebro.secretos import Llave, ocultar as _ocultar_llave

ARCHIVO = "twitch.yaml"
URL_TOKEN = "https://id.twitch.tv/oauth2/token"
MARCA = "«secreto»"
_CAMPOS = ("client_id", "client_secret", "access_token", "refresh_token", "broadcaster_id", "bot_id")
_CAMPOS_CANAL = ("canal_access_token", "canal_refresh_token")


class SinCredenciales(RuntimeError):
    """No hay credenciales de Twitch (o no se pueden leer). El mensaje dice dónde ponerlas, nunca su valor."""


class ErrorTwitch(RuntimeError):
    """Twitch (Helix o el OAuth) respondió mal. El mensaje nunca lleva secretos ni encabezados."""


class ErrorIrreparable(ErrorTwitch):
    """Sin vuelta atrás (el par de tokens nuevo no se pudo guardar): el servicio debe parar, no reintentar."""


@dataclass
class Credenciales:
    client_id: str
    client_secret: Llave = field(repr=False)
    access_token: Llave = field(repr=False)
    refresh_token: Llave = field(repr=False)
    broadcaster_id: str = ""
    bot_id: str = ""
    canal_access_token: Llave | None = field(default=None, repr=False)
    canal_refresh_token: Llave | None = field(default=None, repr=False)

    @property
    def tiene_canal(self) -> bool:
        """¿Está provisto el OAuth del canal? Sin él, subs/bits/canjes no se pueden suscribir."""
        return self.canal_access_token is not None and self.canal_refresh_token is not None

    def valores(self) -> list[str]:
        valores = [self.client_secret.valor(), self.access_token.valor(), self.refresh_token.valor()]
        if self.tiene_canal:
            valores += [self.canal_access_token.valor(), self.canal_refresh_token.valor()]
        return valores

    def encabezados(self) -> dict[str, str]:
        return {"Client-Id": self.client_id, "Authorization": f"Bearer {self.access_token.valor()}"}

    def encabezados_canal(self) -> dict[str, str]:
        if not self.tiene_canal:
            raise ErrorTwitch("falta el OAuth del canal en el archivo de secretos: Twitch exige el "
                              "token del canal para este tipo de suscripción (pendiente del manager)")
        return {"Client-Id": self.client_id, "Authorization": f"Bearer {self.canal_access_token.valor()}"}


def ocultar(texto: str, cred: Credenciales | None = None) -> str:
    """Todo lo que sea (o parezca) un secreto de Twitch queda como «secreto»."""
    texto = texto or ""
    if cred is not None:
        for valor in cred.valores():
            if valor:
                texto = texto.replace(valor, MARCA)
    texto = _ocultar_llave(texto)
    return texto.replace("«key»", MARCA)


def ruta_secretos(datos: Path, entorno: Mapping[str, str] | None = None) -> Path:
    entorno = os.environ if entorno is None else entorno
    return Path(entorno.get("TWITCH_SECRETOS_FILE") or Path(datos) / "secretos" / ARCHIVO)


def cargar(ruta: Path) -> Credenciales:
    ruta = Path(ruta)
    if not ruta.is_file():
        raise SinCredenciales(f"faltan las credenciales de Twitch: ponlas en {ruta} (modo 0600) "
                              "con `client_id`, `client_secret`, `access_token`, `refresh_token`, "
                              "`broadcaster_id` y `bot_id`; la aplicación y la cuenta del bot las crea "
                              "el manager en dev.twitch.tv y los secretos nunca van al chat ni al repo")
    try:
        contenido = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as e:
        raise SinCredenciales(f"no puedo leer {ruta}: {type(e).__name__}") from None
    if not isinstance(contenido, dict):
        raise SinCredenciales(f"{ruta} debe ser un YAML con los campos {list(_CAMPOS)}")
    faltan = [c for c in _CAMPOS if not str(contenido.get(c) or "").strip()]
    if faltan:
        raise SinCredenciales(f"a {ruta} le faltan campos: {faltan} (no pongas sus valores en el chat)")
    canal = [c for c in _CAMPOS_CANAL if str(contenido.get(c) or "").strip()]
    if canal and len(canal) != len(_CAMPOS_CANAL):
        raise SinCredenciales(f"a {ruta} le falta parte del OAuth del canal: "
                              f"{[c for c in _CAMPOS_CANAL if c not in canal]} (el par va junto o no va)")
    return Credenciales(client_id=str(contenido["client_id"]).strip(),
                        client_secret=Llave(str(contenido["client_secret"])),
                        access_token=Llave(str(contenido["access_token"])),
                        refresh_token=Llave(str(contenido["refresh_token"])),
                        broadcaster_id=str(contenido["broadcaster_id"]).strip(),
                        bot_id=str(contenido["bot_id"]).strip(),
                        canal_access_token=Llave(str(contenido["canal_access_token"])) if canal else None,
                        canal_refresh_token=Llave(str(contenido["canal_refresh_token"])) if canal else None)


def guardar(ruta: Path, cred: Credenciales) -> Path:
    """Escribe las credenciales (tras un refresco, el par de tokens cambia), solo para su dueño: 0600."""
    ruta = Path(ruta)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    datos = {"client_id": cred.client_id, "client_secret": cred.client_secret.valor(),
             "access_token": cred.access_token.valor(), "refresh_token": cred.refresh_token.valor(),
             "broadcaster_id": cred.broadcaster_id, "bot_id": cred.bot_id}
    if cred.tiene_canal:
        datos["canal_access_token"] = cred.canal_access_token.valor()
        datos["canal_refresh_token"] = cred.canal_refresh_token.valor()
    ruta.touch(mode=0o600, exist_ok=True)
    ruta.chmod(0o600)
    ruta.write_text(yaml.safe_dump(datos, allow_unicode=True), encoding="utf-8")
    ruta.chmod(0o600)
    return ruta


def avisos_de_permisos(ruta: Path) -> list[str]:
    """Si el archivo no es 0600, se avisa (sin valores): cualquiera con acceso a la carpeta podría leerlo."""
    try:
        modo = Path(ruta).stat().st_mode & 0o777
    except OSError:
        return []
    return [] if modo == 0o600 else [f"{ruta} tiene modo {modo:o}; debería ser 600"]


def refrescar(cred: Credenciales, ruta: Path, *, cliente: httpx.Client | None = None,
              url_token: str = URL_TOKEN, para_canal: bool = False) -> Credenciales:
    """Pide un token nuevo con el de refresco y guarda el par rotado. Nunca imprime ninguno de los dos.

    Con `para_canal` se refresca el par del canal y el del bot queda intacto
    (y al revés): cada OAuth rota por su lado. Twitch invalida el
    `refresh_token` anterior al emitir el nuevo: por eso se guarda ANTES de
    devolver las credenciales nuevas; si guardar falla, el error se dice sin
    valores y el servicio debe parar (el token viejo ya no sirve y el nuevo
    se perdería).
    """
    if para_canal and not cred.tiene_canal:
        raise ErrorTwitch("falta el OAuth del canal en el archivo de secretos: no hay token que refrescar")
    refresco = cred.canal_refresh_token if para_canal else cred.refresh_token
    http = cliente or httpx.Client(timeout=30.0)
    try:
        r = http.post(url_token, data={"grant_type": "refresh_token",
                                       "refresh_token": refresco.valor(),
                                       "client_id": cred.client_id,
                                       "client_secret": cred.client_secret.valor()})
    except httpx.HTTPError as e:
        raise ErrorTwitch(ocultar(f"sin red al refrescar el token de Twitch ({type(e).__name__})", cred)) from None
    if r.status_code != 200:
        raise ErrorTwitch(ocultar(f"Twitch rechazó el refresco del token (HTTP {r.status_code}); "
                                  "revisa las credenciales en el archivo de secretos", cred))
    try:
        datos = r.json()
        nuevas = Credenciales(client_id=cred.client_id, client_secret=cred.client_secret,
                              access_token=cred.access_token, refresh_token=cred.refresh_token,
                              broadcaster_id=cred.broadcaster_id, bot_id=cred.bot_id,
                              canal_access_token=cred.canal_access_token,
                              canal_refresh_token=cred.canal_refresh_token)
        if para_canal:
            nuevas.canal_access_token = Llave(str(datos["access_token"]))
            nuevas.canal_refresh_token = Llave(str(datos["refresh_token"]))
        else:
            nuevas.access_token = Llave(str(datos["access_token"]))
            nuevas.refresh_token = Llave(str(datos["refresh_token"]))
    except (ValueError, KeyError, TypeError) as e:
        raise ErrorTwitch(ocultar(f"la respuesta del refresco de Twitch no trae los tokens ({type(e).__name__})",
                                  cred)) from None
    try:
        guardar(ruta, nuevas)
    except OSError as e:
        # El refresh_token viejo ya quedó invalidado por Twitch y el nuevo solo vive en
        # memoria: si no se pudo guardar, seguir corriendo es perder las credenciales.
        raise ErrorIrreparable(ocultar(
            f"no pude guardar el token nuevo de Twitch ({type(e).__name__}); el de refresco "
            "anterior ya no sirve y el nuevo se perdería: el servicio debe parar", cred)) from None
    return nuevas
