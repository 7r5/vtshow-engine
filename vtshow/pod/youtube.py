"""Salida a YouTube del pod (issue #100): el espejo del stream, con el mismo relé del #96.

YouTube recibe **el mismo flujo** que Twitch, de **una sola codificación**: FFmpeg transmite al
repartidor local (`vtshow.pod.reparto`), que copia cada mensaje RTMP a los dos relés, y cada relé
hace lo suyo con su clave — este módulo es el relé de YouTube, con la misma pieza que el de Twitch
(`ReleTwitch` con `nombre="youtube"`), sin copiar su lógica.

Lo propio de YouTube aquí:

- **El destino se valida contra el ingest oficial**: solo `rtmps://` a `a.rtmps.youtube.com` o
  `b.rtmps.youtube.com` (los hosts de ingesta RTMPS que publica la documentación de YouTube Live).
  Otro host hace que el relé no arranque, con el «no arrancó» limpio de siempre: un destino
  equivocado no debe descubrirse con el show al aire.
- **Su caída no toca a Twitch.** Si YouTube rechaza o se cae, este relé cierra su conexión, el
  repartidor le reconecta con espera creciente y Twitch sigue. La caída se avisa al Núcleo como
  alarma `salida_youtube` (con clave, sin duplicarse) y se resuelve sola al recuperarse.
- **La misma autorización que Twitch**: sin autorización de autonomía vigente para el personaje
  no se sale, y si se revoca o vence, el vigilante del relé corta también esta salida.
- **La clave, igual que en #96**: se lee una sola vez de su archivo de secretos y nunca aparece
  en argumentos, entorno, registros ni errores.
"""
from __future__ import annotations

import argparse
import sys
import time
from typing import Callable
from urllib.parse import urlsplit

from .arranque import ErrorArranque
from .twitch import AlarmasApi, AutorizacionApi, ReleTwitch, leer_clave

# Los hosts de ingesta RTMPS de YouTube Live (documentación oficial de YouTube Live): el principal
# y su respaldo. Sin IP fija: el nombre se resuelve al conectar, como manda el issue.
HOSTS_YOUTUBE = {"a.rtmps.youtube.com", "b.rtmps.youtube.com"}

CLAVE_ALARMA = "salida_youtube"


def _registrar(texto: str) -> None:
    print(f"[rele-youtube] {texto}", file=sys.stderr, flush=True)


def es_destino_youtube(url: str) -> bool:
    """¿Es el ingest oficial de YouTube por RTMPS? Otro esquema u otro host, no."""
    partes = urlsplit(url)
    return partes.scheme == "rtmps" and (partes.hostname or "").lower() in HOSTS_YOUTUBE


def revisar_destino_youtube(destino: str) -> None:
    """El destino de YouTube o un «no arrancó» limpio: nunca un traceback ni una salida a otro host."""
    partes = urlsplit(destino)
    if partes.scheme != "rtmps" or not partes.hostname:
        raise ErrorArranque(f"youtube: el destino tiene que ser rtmps://<host oficial>/live2 (sin la clave), "
                            f"no «{destino.split('/')[0]}//…»")
    if partes.hostname.lower() not in HOSTS_YOUTUBE:
        raise ErrorArranque(f"youtube: «{partes.hostname}» no es el ingest oficial de YouTube "
                            f"({' o '.join(sorted(HOSTS_YOUTUBE))}): el pod no arranca")


def hacer_rele(*, puerto: int, destino: str, clave: str, autorizacion: Callable[[], bool],
               personaje: str = "", alarmas: AlarmasApi | None = None,
               registrar: Callable[[str], None] = _registrar, **kwargs) -> ReleTwitch:
    """El relé de YouTube: el del #96 con su nombre, su clave y los avisos de su alarma.

    La alarma se levanta al perder el remoto (una vez por caída) y se resuelve al recuperarlo;
    el motivo que viaja en el mensaje es el del cierre, que nunca trae la clave."""
    revisar_destino_youtube(destino)

    def al_perder(motivo: str) -> None:
        registrar(f"la salida a YouTube se cayó: {motivo}")
        if alarmas is not None:
            alarmas.levantar(CLAVE_ALARMA, "aviso",
                             f"la salida a YouTube se cayó ({motivo}); Twitch sigue y YouTube se reconecta solo")

    def al_recuperar() -> None:
        registrar("la salida a YouTube volvió")
        if alarmas is not None:
            alarmas.resolver(CLAVE_ALARMA)

    return ReleTwitch(puerto=puerto, destino=destino, clave=clave, autorizacion=autorizacion,
                      personaje=personaje, registrar=registrar, nombre="youtube",
                      al_perder_remoto=al_perder, al_recuperar_remoto=al_recuperar, **kwargs)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="vtshow.pod.youtube", description="Relé local del espejo a YouTube del pod")
    ap.add_argument("--puerto", type=int, required=True)
    ap.add_argument("--destino", required=True, help="rtmps://a.rtmps.youtube.com:443/live2 (sin la clave)")
    ap.add_argument("--clave-archivo", required=True, help="el archivo de secretos con la clave (solo su ruta)")
    ap.add_argument("--api", required=True, help="la URL privada de la API del Núcleo")
    ap.add_argument("--personaje", required=True)
    ap.add_argument("--token-archivo", required=True, help="el archivo con el token para la API (solo su ruta)")
    ap.add_argument("--revision-s", type=float, default=30.0)
    a = ap.parse_args(argv)
    try:
        clave = leer_clave(a.clave_archivo)                       # una sola lectura en todo el proceso
        autorizacion = AutorizacionApi(a.api, a.personaje, a.token_archivo, registrar=_registrar)
        alarmas = AlarmasApi(a.api, a.personaje, a.token_archivo, registrar=_registrar)
        rele = hacer_rele(puerto=a.puerto, destino=a.destino, clave=clave,
                          autorizacion=autorizacion, personaje=a.personaje,
                          alarmas=alarmas, registrar=_registrar, revision_s=a.revision_s)
        if not rele.autorizacion():
            _registrar("no hay autorización de autonomía vigente para este personaje: el relé no arranca")
            return 2
        rele.iniciar()
    except ErrorArranque as e:
        _registrar(f"no arrancó: {e.detalle or e}")
        return 2
    try:
        while rele.vivo():
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        rele.detener()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
