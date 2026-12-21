"""El Conductor como servicio: el proceso que corre dentro del pod (y en cualquier máquina con el show).

    vtshow conductor --api <URL del Núcleo> --personaje <slug> --token-archivo <archivo>

Arma el Conductor de verdad contra la API del Núcleo:

    ClienteHttp ──► la fila del Núcleo (token «conductor», alcances fila y voz)
    VozReal     ──► ClienteVoz (pide el audio al Núcleo) + ReproductorPod (lo deja en la carpeta de
                    audio que sirve la página del avatar y le manda `hablar`)
    EscenaWeb / AvatarWeb ──► el show que ya sirve el pod (127.0.0.1:8773 y :8772, sin publicar)

El token entra por archivo (`--token-archivo`, en el pod un secreto montado) o por
`VTSHOW_TOKEN_CONDUCTOR`: nunca como argumento, nunca en los registros.
"""
from __future__ import annotations

import hashlib
import logging
import os
import signal
import sys
import threading
from pathlib import Path
from typing import Mapping

import httpx

from ..adaptadores.voz import VozReal
from ..avatar.cliente import AvatarWeb
from ..errores import ErrorVtshow
from ..escenas.cliente import EscenaWeb
from ..reloj import Reloj, RelojReal
from ..voz.cliente import ClienteVoz
from ..voz.servicio import Dicho
from .cliente import ClienteHttp
from .conductor import Conductor
from .esperas import RegistroEsperas

log = logging.getLogger("vtshow.conductor")

TOKEN_ENV = "VTSHOW_TOKEN_CONDUCTOR"


class SinToken(ErrorVtshow):
    estado_http = 500


def leer_token(entorno: Mapping[str, str], archivo: str | None) -> str:
    """El token del Conductor: primero el archivo (el secreto montado del pod), luego el entorno.

    Nunca un argumento de la línea de comandos: eso se ve en `ps` y en los registros de Docker."""
    if archivo:
        try:
            token = Path(archivo).read_text(encoding="utf-8").strip()
        except OSError as e:
            raise SinToken("falta_token_conductor", f"no se pudo leer el token del Conductor en {archivo} ({type(e).__name__})") from e
        if token:
            return token
        raise SinToken("falta_token_conductor", f"el archivo del token del Conductor está vacío: {archivo}")
    token = (entorno.get(TOKEN_ENV) or "").strip()
    if not token:
        raise SinToken("falta_token_conductor",
                       f"falta el token del Conductor: --token-archivo o {TOKEN_ENV} "
                       "(se crea en el NAS con `vtshow token nuevo --cliente conductor --personaje <slug>`)")
    return token


class _FiltroToken(logging.Filter):
    """El token no sale en ningún registro: si algo lo trae en el mensaje, se tapa."""

    def __init__(self, token: str):
        super().__init__()
        self._token = token

    def filter(self, record: logging.LogRecord) -> bool:
        if self._token and self._token in record.getMessage():
            record.msg = record.getMessage().replace(self._token, "•••")
            record.args = ()
        return True


# ── el reproductor del pod ──────────────────────────────────────────

class ReproductorPod:
    """La bocina del pod es la página del avatar: el WAV se deja en la carpeta de audio que ella sirve
    (`<carpeta>/voz/…`, la misma raíz de `/audio/<ref>` de donde salen las canciones) y se le manda
    `hablar` con la `ref` y el SHA-256 de lo escrito. Que terminó se lee de su estado, no de un reloj:
    si la página no reporta, no se sabe, y el Conductor espera y avisa como con todo lo demás."""

    def __init__(self, carpeta_audio: Path | str, avatar: AvatarWeb):
        self.carpeta = Path(carpeta_audio) / "voz"
        self.avatar = avatar
        self.refs: dict[str, str] = {}

    def iniciar(self, clave: str, dicho: Dicho) -> None:
        datos = dicho.a_wav()
        nombre = f"{hashlib.sha256(clave.encode()).hexdigest()[:16]}.wav"
        self.carpeta.mkdir(parents=True, exist_ok=True)
        # Un corte a media escritura de la corrida anterior deja «*.tmp» sueltos: la carpeta es un
        # bind del host y nadie más los limpia, así que se barren al iniciar cada línea.
        for resto in self.carpeta.glob("*.tmp"):
            resto.unlink(missing_ok=True)
        destino = self.carpeta / nombre
        tmp = destino.with_suffix(".tmp")
        tmp.write_bytes(datos)
        os.replace(tmp, destino)                    # entero o nada: la página verifica el SHA-256 al bajarlo
        ref = f"voz/{nombre}"
        self.refs[clave] = ref
        self.avatar.hablar(clave, ref, hashlib.sha256(datos).hexdigest())

    def estado(self, clave: str) -> str:
        estado = self.avatar.voz_estado(clave)
        if estado == "terminado":
            # La página ya acabó de sonar el WAV: se borra y se suelta su referencia. Sin esto la
            # carpeta del bind y `self.refs` crecían una entrada por línea durante todo el stream.
            ref = self.refs.pop(clave, None)
            if ref:
                (self.carpeta / Path(ref).name).unlink(missing_ok=True)
        return estado

    def detener(self) -> None:
        self.avatar.callar()


# ── armar y servir ──────────────────────────────────────────────────

def armar(api: str, slug: str, token: str, carpeta_audio: Path | str, *, reloj: Reloj | None = None,
          url_avatar: str = "http://127.0.0.1:8772", url_escenas: str = "http://127.0.0.1:8773",
          transporte: httpx.BaseTransport | None = None, espera_canto_ms: int = 5000,
          registro_esperas: Path | str | None = None) -> Conductor:
    """El Conductor del pod, pieza por pieza. `transporte` es solo para las pruebas (un Núcleo de mentira)."""
    reloj = reloj or RelojReal()

    def cliente(base_url: str | None, tiempo_s: float = 30.0) -> httpx.Client:
        kw: dict = {"timeout": tiempo_s}
        if base_url:
            kw["base_url"] = base_url
        if transporte is not None:
            kw["transport"] = transporte
        return httpx.Client(**kw)

    # Las páginas locales (avatar y escenas) responden en milisegundos: su timeout es el de su
    # propio constructor (2 s). Darles el de 30 s del Núcleo dejaba a una página colgada
    # bloqueando un paso medio minuto por intento; los 30 s son solo para el Núcleo, cuyo
    # long-poll de `tomar` espera 25 s (y el lease de la fila es de 15 s).
    avatar = AvatarWeb(url_avatar, cliente=cliente(url_avatar, 2.0))
    escena = EscenaWeb(url_escenas, avatar=avatar, cliente=cliente(url_escenas, 2.0))
    voz = VozReal(ClienteVoz(api, slug, token, cliente=cliente(None)),
                  ReproductorPod(carpeta_audio, avatar), reloj)
    kw = {} if espera_canto_ms is None else {"espera_canto_ms": espera_canto_ms}
    if registro_esperas:
        kw["registro_esperas"] = RegistroEsperas(registro_esperas)
    return Conductor(ClienteHttp(api, slug, token, cliente=cliente(api)), voz, escena, avatar, reloj, **kw)


def servir(*, api: str, slug: str, carpeta_audio: Path | str, token_archivo: str | None = None,
           entorno: Mapping[str, str] | None = None, url_avatar: str = "http://127.0.0.1:8772",
           url_escenas: str = "http://127.0.0.1:8773", espera_canto_ms: int = 5000,
           registro_esperas: Path | str | None = None) -> int:
    entorno = os.environ if entorno is None else entorno
    try:
        token = leer_token(entorno, token_archivo)
    except SinToken as e:
        print(f"✗ {e.detalle or e}", file=sys.stderr)
        return 2
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for h in logging.getLogger().handlers:
        h.addFilter(_FiltroToken(token))
    logging.getLogger("httpx").setLevel(logging.WARNING)      # no cuenta cada petición: la fila se sondea seguido
    conductor = armar(api, slug, token, carpeta_audio, url_avatar=url_avatar, url_escenas=url_escenas,
                      espera_canto_ms=espera_canto_ms, registro_esperas=registro_esperas)
    parar = threading.Event()
    for senal in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(senal, lambda *_: parar.set())
        except ValueError:                                    # fuera del hilo principal (pruebas): sin señales
            pass
    log.info("Conductor de %s contra %s; el show en %s y el avatar en %s", slug, api, url_escenas, url_avatar)
    threading.Thread(target=_bucle_reporte_pod, args=(conductor, parar, url_escenas), daemon=True).start()
    conductor.correr(seguir=lambda: not parar.is_set())
    return 0


def _bucle_reporte_pod(conductor: Conductor, parar: threading.Event, url_escenas: str,
                       intervalo_s: float = 30.0) -> None:
    """El estado del pod al Núcleo cada ~30 s, para el preflight del Programador (#28).

    Sin la configuración del pod no hay reporte (y el preflight lo dirá, no se inventa uno):
    este servicio es el del pod, así que su ausencia es un problema real, no un modo válido.
    Un reporte que falla no tumba al Conductor: el siguiente intento va 30 s después.
    """
    try:
        from ..pod.config import Config as ConfigPod
        cfg = ConfigPod.desde_entorno()
    except Exception as e:  # la config del pod no cargó: sin reporte, y que se sepa por qué
        log.warning("sin reporte del pod: no se pudo leer su configuración (%s)", e)
        return
    while not parar.is_set():
        try:
            _vuelta_de_reporte(conductor, cfg, url_escenas)
        except Exception as e:  # un reporte perdido no es un Conductor caído
            log.warning("el reporte del pod no llegó: %s", e)
        parar.wait(intervalo_s)


def _vuelta_de_reporte(conductor: Conductor, cfg, url_escenas: str) -> None:
    """Una vuelta del reporte del pod: reportar y, solo si no hay show, pedir la escena inicial.

    La escena inicial se pide DESPUÉS de reportar, con lo que el Núcleo responde: el
    estado de la sesión. Antes se decidía con el reloj local del Conductor
    (`ultima_tarea_en`), y un Conductor recién reiniciado — o un BRB de más de 5 min —
    cuenta como «sin show» para ese reloj: al reiniciar a media transmisión, la
    primera vuelta mandaba la página a la escena inicial EN VIVO (review de Claudio
    en #105). El Núcleo es quien sabe si hay show: se pide la escena solo sin sesión
    activa o con la sesión en `preflight`/`espera` (todavía no sale al aire), y
    además solo si el bucle principal no está ejecutando una tarea en este proceso.
    El preflight verifica la escena de vuelta en los reportes siguientes (reevalúa
    hasta la hora de inicio).
    """
    from ..pod import reporte as reporte_pod
    respuesta = conductor.nucleo.reportar_pod(reporte_pod.armar_reporte(cfg, url_escenas=url_escenas))
    sesion = (respuesta or {}).get("sesion")
    if sesion in (None, "preflight", "espera") and not conductor.tarea_en_curso:
        reporte_pod.pedir_escena_inicial(url_escenas)
