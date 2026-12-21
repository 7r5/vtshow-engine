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

Vigilancia (#35): el latido solo sale si el adaptador tuvo actividad real
hace poco (un welcome con suscripción exitosa, un keepalive o una
notificación de EventSub; conectar NO cuenta, y una revocación borra la
actividad); si la entrada muere y no reconecta, el latido se detiene y el
Núcleo alarma en menos de 2 min (y Uptime Kuma deja de recibir el push que
el propio Núcleo reenvía). La reconexión espera con retroceso exponencial
y jitter, para no golpear a Twitch todas a la vez tras una caída general.
Y cada minuto, si el canal está en vivo, se reporta la audiencia de Twitch
al Núcleo (`POST /audiencia`), que alimenta el ritmo del chat.
"""
from __future__ import annotations

import logging
import os
import random
import threading
from collections.abc import Callable
from pathlib import Path

from ..errores import NoAutenticado, SinPermiso
from . import secretos, secretos_youtube
from .base import RegistroEnviados
from .cliente import ClienteHttp
from .twitch import RED, AdaptadorTwitch, Helix, espera_con_jitter
from .youtube import AdaptadorYouTube, ApiYouTube, ErrorChatTerminado, PresupuestoCuota, RegistroPropios

log = logging.getLogger("vtshow.ingesta")

# El latido cuenta como actividad si la entrada trabajó hace menos de esto.
# La cuenta de la alarma, desde el último mensaje del WebSocket: el último
# latido puede salir hasta VENTANA_ACTIVIDAD_S después de esa actividad y
# el Núcleo alarma a los 90 s sin latido, así que el peor caso es
# ~20 + 90 = ~110 s, menos de 2 min. Los keepalives de EventSub llegan cada
# ~10 s, así que 20 s de ventana no apaga una ingesta sana, y el chequeo
# cada INTERVALO_LATIDO_S acota cuánto tarda en notarse el silencio.
VENTANA_ACTIVIDAD_S = 20.0
INTERVALO_LATIDO_S = 10.0
INTERVALO_AUDIENCIA_S = 60.0


def pulso_latido(cliente, adaptador) -> bool:
    """Late solo si el adaptador tuvo actividad real dentro de la ventana.

    Regresa True si se latió. Si la entrada está muerta o reconectando sin
    éxito, no se late: esa ausencia ES la señal de alarma.
    """
    if not adaptador.actividad_reciente(VENTANA_ACTIVIDAD_S):
        return False
    cliente.latido("twitch")
    return True


def pulso_audiencia(cliente, helix) -> int | None:
    """Reporta la audiencia de Twitch si el canal está en vivo; si no, nada."""
    conteo = helix.espectadores()
    if conteo is None:
        return None
    cliente.audiencia(RED, conteo)
    return conteo


def _token(args_token_archivo: str | None) -> str:
    if args_token_archivo:
        return Path(args_token_archivo).read_text(encoding="utf-8").strip()
    return os.environ.get("VTSHOW_TOKEN_INGESTA", "").strip()


def servir(*, datos: Path, api: str, slug: str, token_archivo: str | None = None,
           url_eventsub: str | None = None, url_helix: str | None = None,
           url_token: str | None = None,
           aleatorio: Callable[[], float] = random.random) -> int:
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
    if not getattr(cred, "tiene_canal", False):
        log.warning("sin OAuth del canal en %s: subs, regalos, resubs, bits y canjes no se podrán "
                    "suscribir (Twitch exige el token del canal); chat, follows, raids y AutoMod "
                    "siguen con el token del bot. Pendiente de que el manager lo provea", ruta)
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

    motivo_fatal: list[str] = []

    def latir() -> None:
        while not adaptador.parar.wait(INTERVALO_LATIDO_S):
            try:
                pulso_latido(cliente, adaptador)
            except (NoAutenticado, SinPermiso):
                log.error("la API rechazó el token de la ingesta; el manager decide")
                return
            except Exception:
                log.warning("sin red para latir; sigo", exc_info=True)

    def audiencia() -> None:
        while not adaptador.parar.wait(INTERVALO_AUDIENCIA_S):
            try:
                pulso_audiencia(cliente, helix)
            except (NoAutenticado, SinPermiso):
                log.error("la API rechazó el token de la ingesta; el manager decide")
                return
            except secretos.ErrorIrreparable as e:
                # El par de tokens nuevo no se pudo guardar: seguir sería
                # gastar el refresh token ya rotado. Es fatal, como en la
                # entrada: se anota el motivo y se para todo el servicio.
                log.error("%s; paro", e)
                motivo_fatal.append(str(e))
                adaptador.parar.set()
                return
            except Exception:
                log.warning("no se pudo reportar la audiencia; sigo", exc_info=True)

    def entrada() -> None:
        espera = 1.0
        while not adaptador.parar.is_set():
            actividad_previa = getattr(adaptador, "ultima_actividad", None)
            try:
                adaptador.bucle_entrada()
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
                # Esta espera SÍ se alcanza: por aquí salen una conexión que
                # no se pudo abrir (red o DNS caídos), una suscripción que
                # falla (403/429/5xx de Helix) y una entrega al Núcleo que
                # agotó sus reintentos en el adaptador. Si desde la última
                # caída el adaptador tuvo un welcome bueno (su
                # ultima_actividad avanzó), la espera vuelve a la inicial:
                # sin este reinicio, unos cuantos incidentes viejos dejarían
                # cada caída nueva esperando 30-60 s aunque la entrada
                # llevara horas sana.
                actividad = getattr(adaptador, "ultima_actividad", None)
                if actividad is not None and actividad != actividad_previa:
                    espera = 1.0
                real = espera_con_jitter(espera, aleatorio())
                log.exception("la entrada de Twitch se cayó; reconecto en %.1f s", real)
                adaptador.parar.wait(real)
                espera = min(espera * 2, 60.0)

    hilo_latido = threading.Thread(target=latir, daemon=True, name="ingesta-latido")
    hilo_audiencia = threading.Thread(target=audiencia, daemon=True, name="ingesta-audiencia")
    hilo_entrada = threading.Thread(target=entrada, daemon=True, name="ingesta-entrada")
    hilo_latido.start()
    hilo_audiencia.start()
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
