"""Los servicios de ingesta (Twitch y YouTube): dos bucles (entrada y salida) y un latido.

    vtshow ingesta twitch --api http://nucleo:8770 --personaje <slug> --datos <datos>
    vtshow ingesta youtube --api http://nucleo:8770 --personaje <slug> --datos <datos>

El token del Núcleo (cliente «ingesta») viene de `--token-archivo` o de
`VTSHOW_TOKEN_INGESTA`; las credenciales de Twitch, de
`datos/secretos/twitch.yaml` (0600). Ninguno de los dos se imprime jamás.

Si la entrada se cae (red, EventSub cerrado), reconecta con espera creciente:
la entrega al Núcleo se reintenta en el adaptador con backoff acotado
(EventSub no reentrega a una sesión nueva) y el registro de vistos (más la
deduplicación del Núcleo) evita duplicados. Si las credenciales no están o
Twitch las rechaza de plano, el servicio sale con el motivo, sin secretos.
Un paro fatal (la API rechaza el token, o el par de tokens nuevo no se pudo
guardar tras un refresco) sale con código distinto de 0.
"""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path

from ..errores import NoAutenticado, SinPermiso
from . import secretos, secretos_youtube
from .base import RegistroEnviados
from .cliente import ClienteHttp
from .twitch import AdaptadorTwitch, Helix
from .youtube import AdaptadorYouTube, ApiYouTube, ErrorChatTerminado, PresupuestoCuota, RegistroPropios

log = logging.getLogger("vtshow.ingesta")


def _token(args_token_archivo: str | None) -> str:
    if args_token_archivo:
        return Path(args_token_archivo).read_text(encoding="utf-8").strip()
    return os.environ.get("VTSHOW_TOKEN_INGESTA", "").strip()


def servir(*, datos: Path, api: str, slug: str, token_archivo: str | None = None,
           url_eventsub: str | None = None, url_helix: str | None = None,
           url_token: str | None = None) -> int:
    token = _token(token_archivo)
    if not token:
        print("✗ falta el token del cliente «ingesta»: --token-archivo o VTSHOW_TOKEN_INGESTA "
              "(`vtshow token nuevo --cliente ingesta --personaje <slug>`)")
        return 2
    ruta = secretos.ruta_secretos(datos)
    try:
        cred = secretos.cargar(ruta)
    except secretos.SinCredenciales as e:
        print(f"✗ {e}")
        return 2
    for aviso in secretos.avisos_de_permisos(ruta):
        log.warning("%s", aviso)
    datos = Path(datos)
    cliente = ClienteHttp(api, slug, token)
    helix_kw: dict = {}
    if url_helix:
        helix_kw["base_url"] = url_helix
    if url_token:
        helix_kw["url_token"] = url_token
    helix = Helix(cred, ruta, **helix_kw)
    adaptador = AdaptadorTwitch(
        cliente, helix, enviados=RegistroEnviados(datos / "ingesta-twitch-enviados.json"),
        **({"url_eventsub": url_eventsub} if url_eventsub else {}))

    def latir() -> None:
        while not adaptador.parar.wait(30):
            try:
                cliente.latido("twitch")
            except (NoAutenticado, SinPermiso):
                log.error("la API rechazó el token de la ingesta; el manager decide")
                return
            except Exception:
                log.warning("sin red para latir; sigo", exc_info=True)

    motivo_fatal: list[str] = []

    def entrada() -> None:
        espera = 1.0
        while not adaptador.parar.is_set():
            try:
                adaptador.bucle_entrada()
                espera = 1.0
            except (NoAutenticado, SinPermiso) as e:
                log.error("la API rechazó el token de la ingesta (%s); paro", e)
                motivo_fatal.append("la API rechazó el token de la ingesta")
                adaptador.parar.set()
                return
            except secretos.ErrorIrreparable as e:
                log.error("%s; paro", e)
                motivo_fatal.append(str(e))
                adaptador.parar.set()
                return
            except Exception:
                log.exception("la entrada de Twitch se cayó; reconecto en %.0f s", espera)
                adaptador.parar.wait(espera)
                espera = min(espera * 2, 60.0)

    hilo_latido = threading.Thread(target=latir, daemon=True, name="ingesta-latido")
    hilo_entrada = threading.Thread(target=entrada, daemon=True, name="ingesta-entrada")
    hilo_latido.start()
    hilo_entrada.start()
    log.info("ingesta de Twitch en marcha para %s (canal %s)", slug, cred.broadcaster_id)
    try:
        while hilo_entrada.is_alive():
            adaptador.bucle_salida(max_pasos=1)
    except KeyboardInterrupt:
        pass
    except secretos.ErrorIrreparable as e:
        log.error("%s; paro", e)
        motivo_fatal.append(str(e))
    finally:
        adaptador.parar.set()
    return 1 if motivo_fatal else 0


def servir_youtube(*, datos: Path, api: str, slug: str, token_archivo: str | None = None,
                   url_api: str | None = None, url_token: str | None = None,
                   tope_cuota: int | None = None) -> int:
    """El servicio de ingesta de YouTube: sondeo de entrada, salida y un latido.

        vtshow ingesta youtube --api http://nucleo:8770 --personaje <slug> --datos <datos>

    Las credenciales de YouTube viven en `datos/secretos/youtube.yaml`
    (0600); el `liveChatId` sale de ahí si el manager lo dejó, y si no, de
    la transmisión activa del canal (`liveBroadcasts.list`). Sin transmisión
    activa el servicio NO sale: el adaptador rebusca la transmisión con
    cadencia lenta hasta que aparezca (y lo mismo cuando un chat termina).
    La cuota del día la lleva el adaptador en su libro en disco, y la
    búsqueda inicial también se cobra de ese libro.
    """
    token = _token(token_archivo)
    if not token:
        print("✗ falta el token del cliente «ingesta»: --token-archivo o VTSHOW_TOKEN_INGESTA "
              "(`vtshow token nuevo --cliente ingesta --personaje <slug>`)")
        return 2
    ruta = secretos_youtube.ruta_secretos(datos)
    try:
        cred = secretos_youtube.cargar(ruta)
    except secretos_youtube.SinCredenciales as e:
        print(f"✗ {e}")
        return 2
    for aviso in secretos_youtube.avisos_de_permisos(ruta):
        log.warning("%s", aviso)
    datos = Path(datos)
    cliente = ClienteHttp(api, slug, token)
    api_kw: dict = {}
    if url_api:
        api_kw["base_url"] = url_api
    if url_token:
        api_kw["url_token"] = url_token
    presupuesto = PresupuestoCuota(datos / "ingesta-youtube-cuota.json",
                                   **({"tope": tope_cuota} if tope_cuota else {}))
    avisos_pendientes: list[str] = []

    def cobrar_busqueda(costo: int) -> None:
        # La búsqueda inicial también cuesta cuota (liveBroadcasts.list): se
        # anota en el mismo libro; sus avisos se entregan al crear el adaptador.
        avisos_pendientes.extend(presupuesto.registrar(costo))

    api_yt = ApiYouTube(cred, ruta, cobrar=cobrar_busqueda, **api_kw)
    live_chat_id = cred.live_chat_id
    if not live_chat_id:
        try:
            live_chat_id = api_yt.chat_en_vivo() or ""
        except ErrorChatTerminado:
            live_chat_id = ""
        except secretos_youtube.ErrorTwitch as e:
            print(f"✗ no pude buscar la transmisión activa de YouTube: {e}")
            return 2
    if not live_chat_id:
        log.warning("sin transmisión activa en YouTube al arrancar: el adaptador la "
                    "rebuscará con cadencia lenta hasta que aparezca")
    adaptador = AdaptadorYouTube(
        cliente, api_yt, live_chat_id or None,
        enviados=RegistroEnviados(datos / "ingesta-youtube-enviados.json"),
        propios=RegistroPropios(datos / "ingesta-youtube-propios.json"),
        presupuesto=presupuesto)
    if avisos_pendientes:
        adaptador._avisar(avisos_pendientes)

    def latir() -> None:
        while not adaptador.parar.wait(30):
            try:
                cliente.latido("youtube")
            except (NoAutenticado, SinPermiso):
                log.error("la API rechazó el token de la ingesta; el manager decide")
                return
            except Exception:
                log.warning("sin red para latir; sigo", exc_info=True)

    motivo_fatal: list[str] = []

    def entrada() -> None:
        espera = 1.0
        while not adaptador.parar.is_set():
            try:
                adaptador.bucle_entrada()
                espera = 1.0
            except (NoAutenticado, SinPermiso) as e:
                log.error("la API rechazó el token de la ingesta (%s); paro", e)
                motivo_fatal.append("la API rechazó el token de la ingesta")
                adaptador.parar.set()
                return
            except secretos_youtube.ErrorIrreparable as e:
                log.error("%s; paro", e)
                motivo_fatal.append(str(e))
                adaptador.parar.set()
                return
            except Exception:
                log.exception("la entrada de YouTube se cayó; reconecto en %.0f s", espera)
                adaptador.parar.wait(espera)
                espera = min(espera * 2, 60.0)

    hilo_latido = threading.Thread(target=latir, daemon=True, name="ingesta-youtube-latido")
    hilo_entrada = threading.Thread(target=entrada, daemon=True, name="ingesta-youtube-entrada")
    hilo_latido.start()
    hilo_entrada.start()
    log.info("ingesta de YouTube en marcha para %s (canal %s)", slug, cred.canal_id)
    try:
        while hilo_entrada.is_alive():
            adaptador.bucle_salida(max_pasos=1)
    except KeyboardInterrupt:
        pass
    except secretos_youtube.ErrorIrreparable as e:
        log.error("%s; paro", e)
        motivo_fatal.append(str(e))
    finally:
        adaptador.parar.set()
    return 1 if motivo_fatal else 0
