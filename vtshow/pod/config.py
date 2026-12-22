"""Configuración del pod: todo sale de variables `VTSHOW_POD_*`, con valores del hito 2 por defecto.

El destino de la transmisión tiene que ser local. Es la regla del hito: «MediaMTX como destino RTMP local
(nunca Twitch)». Una URL pública se rechaza al arrancar, antes de abrir nada, salvo que alguien lo pida
a propósito con `VTSHOW_POD_PERMITIR_REMOTO=1` (hito 7, con la clave en los secretos, no aquí).
"""
from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from ..errores import ErrorVtshow

# Un nombre de host que existe solo dentro de la red de Docker o de la propia máquina.
HOSTS_LOCALES = {"localhost", "host.docker.internal", "host.containers.internal", "gateway.docker.internal"}

# El rango CGNAT (100.64.0.0/10) es el de Tailscale: la red privada del despliegue. `ipaddress`
# no lo marca ni privado ni global (es espacio compartido), así que sin esta red la dirección
# del NAS en la tailnet se rechazaba como «no privada» y el Conductor no podía arrancar (#167).
_RED_CGNAT = ipaddress.ip_network("100.64.0.0/10")


def _ip_es_privada(ip) -> bool:
    """Privada a estos efectos: esta máquina, la red local o la red privada (incluida la CGNAT)."""
    return ip.is_loopback or ip.is_private or ip.is_link_local or ip in _RED_CGNAT


class ConfigPodInvalida(ErrorVtshow):
    estado_http = 400


def es_destino_local(url: str) -> bool:
    """¿El destino RTMP está en esta máquina o en su red privada? Sin red pública, sin Twitch."""
    partes = urlsplit(url)
    if partes.scheme != "rtmp":                  # rtmps es el de Twitch; el local no cifra
        return False
    host = (partes.hostname or "").lower()
    if not host:
        return False
    if host in HOSTS_LOCALES:
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        # «mediamtx»: un nombre sin puntos es un servicio de la red de Docker. Un nombre con
        # puntos (live.twitch.tv, a.contribute.live-video.net) es de internet.
        return "." not in host
    return _ip_es_privada(ip)


def es_api_privada(url: str) -> bool:
    """¿La API del Núcleo se alcanza sin salir a internet? La del NAS vive en la red privada (o en la de
    Docker, o en esta máquina): un nombre sin puntos es un servicio de la red, una IP tiene que ser
    privada o de esta máquina, y un nombre con puntos solo vale si es de esta máquina. Y nada de
    credenciales en la URL: el token del Conductor va en su archivo, nunca aquí."""
    partes = urlsplit(url)
    if partes.scheme not in ("http", "https") or partes.username or partes.password:
        return False
    host = (partes.hostname or "").lower()
    if not host:
        return False
    if host in HOSTS_LOCALES:
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return "." not in host
    return _ip_es_privada(ip)


def _entero(entorno, clave: str, defecto: int, minimo: int, maximo: int) -> int:
    crudo = entorno.get(clave)
    if crudo in (None, ""):
        return defecto
    try:
        valor = int(crudo)
    except ValueError:
        raise ConfigPodInvalida("config_pod", f"{clave} tiene que ser un número entero, no «{crudo}»") from None
    if not minimo <= valor <= maximo:
        raise ConfigPodInvalida("config_pod", f"{clave} va de {minimo} a {maximo}, no {valor}")
    return valor


@dataclass(frozen=True)
class Config:
    ancho: int = 1280
    alto: int = 720
    fps: int = 30
    kbps: int = 3000                       # constantes: min = max = esto
    audio_kbps: int = 160
    clave_cada_s: int = 2                  # fotograma clave cada 2 s: lo pide Twitch
    preset: str = "veryfast"
    pantalla: str = ":99"
    sumidero: str = "escena"               # el sumidero virtual de PulseAudio; su monitor es lo que se graba
    destino: str = "rtmp://mediamtx:1935/escena"
    permitir_remoto: bool = False
    escena_url: str = "http://127.0.0.1:8780/"
    escena_puerto: int = 8780
    escena_dir: str = ""                   # vacío: la página mínima del paquete
    escena_cmd: tuple[str, ...] = ()       # si no está vacío, sirve la escena este programa (p. ej. el avatar web)
    chromium: str = "chromium"
    ffmpeg: str = "ffmpeg"
    ffmpeg_sin_thp: bool = True            # FFmpeg sin páginas enormes (issue #15); VTSHOW_POD_FFMPEG_THP=1 las deja
    ejecucion: str = "/run/vtshow"         # estado, registros y el socket de PulseAudio
    corte_dir: str = ""                    # carpeta del archivo `corte`; vacío: la de ejecución. En el despliegue es un volumen (sobrevive al contenedor)
    espera_arranque_s: float = 60.0        # cada pieza tiene este tiempo para estar lista
    silencio_ffmpeg_max_s: float = 30.0    # sin progreso de FFmpeg más tiempo que esto, se declara caído
    reposo_s: float = 8.0                  # tras abrir Chromium y antes de capturar: ver docs/decisiones.md, «El reposo»
    audio_retardo_ms: int = 0              # atrasa (+) o adelanta (−) el audio: corrige un desfase CONSTANTE medido
    extra_chromium: tuple[str, ...] = field(default_factory=tuple)
    # El Conductor dentro del pod (apagado por defecto: un pod de medición sin NAS no lo puede alimentar).
    conductor: bool = False
    conductor_personaje: str = ""          # el slug cuyo show conduce
    api_url: str = ""                      # la API del Núcleo, por la red privada (VTSHOW_API_URL)
    conductor_token_archivo: str = ""      # el secreto montado con el token «conductor»: solo su ruta, nunca el token
    conductor_audio: str = ""              # la carpeta de audio que sirve el avatar; vacío: $VTSHOW_DATOS/personajes/<slug>
    conductor_max_reinicios: int = 3       # caídas del Conductor que el supervisor repone antes de declarar el pod caído
    conductor_esperas: str = ""            # archivo donde el Conductor anota cuánto tarda en arrancar cada canción (#133); vacío: no anota
    # La salida a Twitch (issue #96): FFmpeg transmite al relé local y el relé a Twitch con la clave.
    twitch: bool = False                   # apagada por defecto: sin esto, el pod es el del hito 2 (solo local)
    twitch_destino: str = "rtmps://live.twitch.tv:443/app"   # el ingest de Twitch, SIN la clave (va en su secreto)
    twitch_clave_archivo: str = ""         # el secreto montado con la clave: solo su ruta, nunca la clave
    twitch_personaje: str = ""             # el slug cuya autorización de autonomía manda; vacío: el del Conductor
    twitch_rele_puerto: int = 1936         # el puerto local del relé (FFmpeg → relé → Twitch)
    twitch_token_archivo: str = ""         # el token para consultar la autorización a la API; vacío: el del Conductor
    # El espejo a YouTube (issue #100): la misma codificación, repartida en local a los dos relés.
    youtube: bool = False                  # apagado por defecto: sin esto, la salida es solo Twitch (o solo local)
    youtube_destino: str = "rtmps://a.rtmps.youtube.com:443/live2"   # el ingest oficial de YouTube, SIN la clave
    youtube_clave_archivo: str = ""        # el secreto montado con la clave de YouTube: solo su ruta
    youtube_rele_puerto: int = 1937        # el puerto local del relé de YouTube (repartidor → relé → YouTube)
    reparto_puerto: int = 1938             # el puerto local del repartidor (FFmpeg → repartidor → los dos relés)
    youtube_personaje: str = ""            # el slug cuya autorización manda; vacío: el de Twitch

    @property
    def destino_efectivo(self) -> str:
        """A dónde transmite FFmpeg de verdad: con el espejo, al repartidor local; con solo Twitch,
        a su relé local; siempre con el marcador en el lugar de la clave (la clave jamás llega a
        FFmpeg: ni a su argv, ni a su registro)."""
        if self.youtube:
            from .twitch import MARCADOR
            return f"rtmp://127.0.0.1:{self.reparto_puerto}/app/{MARCADOR}"
        if self.twitch:
            from .twitch import MARCADOR
            return f"rtmp://127.0.0.1:{self.twitch_rele_puerto}/app/{MARCADOR}"
        return self.destino

    @property
    def personaje_twitch(self) -> str:
        return self.twitch_personaje or self.conductor_personaje

    @property
    def personaje_youtube(self) -> str:
        return self.youtube_personaje or self.personaje_twitch

    @property
    def token_twitch(self) -> str:
        return self.twitch_token_archivo or self.conductor_token_archivo

    def __post_init__(self):
        if self.ancho % 2 or self.alto % 2 or self.ancho < 320 or self.alto < 180:
            raise ConfigPodInvalida("config_pod", "el tamaño tiene que ser par y de al menos 320x180")
        if not 1 <= self.fps <= 60:
            raise ConfigPodInvalida("config_pod", "fps va de 1 a 60")
        if self.kbps < 100 or self.audio_kbps < 32 or self.clave_cada_s < 1:
            raise ConfigPodInvalida("config_pod", "bitrate o intervalo de fotograma clave fuera de rango")
        if not -1000 <= self.audio_retardo_ms <= 2000 or self.reposo_s < 0:
            raise ConfigPodInvalida("config_pod", "el retardo del audio va de −1000 a 2000 ms y el reposo no puede ser negativo")
        if not self.pantalla.startswith(":"):
            raise ConfigPodInvalida("config_pod", f"la pantalla de X es «:N», no «{self.pantalla}»")
        if not self.permitir_remoto and not es_destino_local(self.destino):
            raise ConfigPodInvalida(
                "destino_no_local",
                "el hito 2 transmite solo a un servidor RTMP local (rtmp://mediamtx:1935/escena), nunca a Twitch. "
                f"«{_sin_clave(self.destino)}» no es local")
        if self.conductor:
            if not self.conductor_personaje:
                raise ConfigPodInvalida("config_pod", "con el Conductor encendido hace falta su personaje (VTSHOW_POD_CONDUCTOR_PERSONAJE o VTSHOW_PERSONAJE)")
            if not self.conductor_token_archivo:
                raise ConfigPodInvalida("config_pod", "con el Conductor encendido hace falta el archivo de su token (VTSHOW_POD_CONDUCTOR_TOKEN_ARCHIVO): "
                                                      "el token entra como secreto montado, nunca en una variable con el token mismo")
            if not es_api_privada(self.api_url):
                raise ConfigPodInvalida("api_no_privada",
                                        "la API del Núcleo se alcanza por la red privada (VTSHOW_API_URL), sin credenciales en la URL: "
                                        f"«{self.api_url}» no es una URL privada")
            if not 0 <= self.conductor_max_reinicios <= 20:
                raise ConfigPodInvalida("config_pod", "los reinicios del Conductor van de 0 a 20")
        if self.twitch:
            partes = urlsplit(self.twitch_destino)
            if partes.scheme != "rtmps" or not partes.hostname:
                raise ConfigPodInvalida("config_pod", "el destino de Twitch tiene que ser rtmps://<host>[:puerto]/… "
                                                      f"(sin la clave), no «{_sin_clave(self.twitch_destino)}»")
            try:
                puerto_destino = partes.port
            except ValueError:
                raise ConfigPodInvalida("config_pod", "el puerto del destino de Twitch no es un número válido") from None
            if puerto_destino is not None and not 1 <= puerto_destino <= 65535:
                raise ConfigPodInvalida("config_pod", f"el puerto del destino de Twitch va de 1 a 65535, no {puerto_destino}")
            if not self.twitch_clave_archivo:
                raise ConfigPodInvalida("config_pod", "con la salida a Twitch hace falta el archivo de su clave "
                                                      "(VTSHOW_POD_TWITCH_CLAVE_ARCHIVO): la clave entra como secreto montado, nunca en una variable")
            if not self.personaje_twitch:
                raise ConfigPodInvalida("config_pod", "con la salida a Twitch hace falta su personaje "
                                                      "(VTSHOW_POD_TWITCH_PERSONAJE o VTSHOW_POD_CONDUCTOR_PERSONAJE): su autorización de autonomía es la que manda")
            if not es_api_privada(self.api_url):
                raise ConfigPodInvalida("api_no_privada",
                                        "con la salida a Twitch el pod consulta la autorización a la API del Núcleo por la red privada "
                                        f"(VTSHOW_API_URL), sin credenciales en la URL: «{self.api_url}» no es una URL privada")
            if not self.token_twitch:
                raise ConfigPodInvalida("config_pod", "con la salida a Twitch hace falta el archivo del token para consultar "
                                                      "la autorización (VTSHOW_POD_TWITCH_TOKEN_ARCHIVO o el del Conductor)")
        if self.youtube:
            if not self.twitch:
                raise ConfigPodInvalida("config_pod", "el espejo a YouTube reparte la salida a Twitch: sin VTSHOW_POD_TWITCH=1 "
                                                      "no hay nada que espejar")
            from .youtube import revisar_destino_youtube
            try:
                revisar_destino_youtube(self.youtube_destino)
            except Exception as e:
                raise ConfigPodInvalida("config_pod", str(getattr(e, "detalle", "") or e)) from e
            if not self.youtube_clave_archivo:
                raise ConfigPodInvalida("config_pod", "con el espejo a YouTube hace falta el archivo de su clave "
                                                      "(VTSHOW_POD_YOUTUBE_CLAVE_ARCHIVO): la clave entra como secreto montado, nunca en una variable")
            if not self.personaje_youtube:
                raise ConfigPodInvalida("config_pod", "con el espejo a YouTube hace falta su personaje "
                                                      "(VTSHOW_POD_YOUTUBE_PERSONAJE, VTSHOW_POD_TWITCH_PERSONAJE o el del Conductor)")
            if len({self.twitch_rele_puerto, self.youtube_rele_puerto, self.reparto_puerto}) < 3:
                raise ConfigPodInvalida("config_pod", "los puertos locales de los dos relés y del repartidor tienen que ser distintos")

    @property
    def fotogramas_por_clave(self) -> int:
        return self.fps * self.clave_cada_s

    @property
    def tam(self) -> str:
        return f"{self.ancho}x{self.alto}"

    @property
    def monitor(self) -> str:
        return f"{self.sumidero}.monitor"

    @property
    def ruta_estado(self) -> Path:
        return Path(self.ejecucion) / "pod.json"

    @property
    def ruta_corte(self) -> Path:
        """El archivo que pide el corte directo de la salida (`vtshow pod cortar`): basta con que exista.

        Es el botón de emergencia del propio pod: no pasa por el Núcleo, ni por el Conductor, ni por
        la red — quien tenga a mano la carpeta del corte lo deja y el supervisor detiene la salida
        en su siguiente vuelta. En el despliegue la carpeta es un VOLUMEN de Docker
        (`VTSHOW_POD_CORTE_DIR`, ver despliegue/pod/compose.yaml): el archivo sobrevive al
        contenedor, así que `vtshow pod reanudar` se puede correr con el contenedor detenido
        (`docker compose run --rm --no-deps pod vtshow pod reanudar`, que comparte el volumen)
        y quitar el corte sin arrancar el pod. Sin volumen (pruebas, a mano) vive en la carpeta
        de ejecución, como antes."""
        return Path(self.corte_dir or self.ejecucion) / "corte"

    @classmethod
    def desde_entorno(cls, entorno=None) -> "Config":
        e = os.environ if entorno is None else entorno
        defecto = cls.__dataclass_fields__
        def texto(clave: str, campo: str) -> str:
            return e.get(clave) or defecto[campo].default

        return cls(
            ancho=_entero(e, "VTSHOW_POD_ANCHO", 1280, 320, 3840),
            alto=_entero(e, "VTSHOW_POD_ALTO", 720, 180, 2160),
            fps=_entero(e, "VTSHOW_POD_FPS", 30, 1, 60),
            kbps=_entero(e, "VTSHOW_POD_KBPS", 3000, 100, 20000),
            audio_kbps=_entero(e, "VTSHOW_POD_AUDIO_KBPS", 160, 32, 512),
            clave_cada_s=_entero(e, "VTSHOW_POD_CLAVE_CADA_S", 2, 1, 10),
            preset=texto("VTSHOW_POD_PRESET", "preset"),
            pantalla=texto("VTSHOW_POD_PANTALLA", "pantalla"),
            sumidero=texto("VTSHOW_POD_SUMIDERO", "sumidero"),
            destino=texto("VTSHOW_POD_DESTINO", "destino"),
            permitir_remoto=e.get("VTSHOW_POD_PERMITIR_REMOTO") == "1",
            escena_url=texto("VTSHOW_POD_ESCENA_URL", "escena_url"),
            escena_puerto=_entero(e, "VTSHOW_POD_ESCENA_PUERTO", 8780, 1024, 65535),
            escena_dir=e.get("VTSHOW_POD_ESCENA_DIR", ""),
            escena_cmd=tuple(_partir(e.get("VTSHOW_POD_ESCENA_CMD", ""))),
            chromium=texto("VTSHOW_POD_CHROMIUM", "chromium"),
            ffmpeg=texto("VTSHOW_POD_FFMPEG", "ffmpeg"),
            ffmpeg_sin_thp=e.get("VTSHOW_POD_FFMPEG_THP") != "1",
            ejecucion=texto("VTSHOW_POD_EJECUCION", "ejecucion"),
            corte_dir=e.get("VTSHOW_POD_CORTE_DIR", ""),
            espera_arranque_s=float(e.get("VTSHOW_POD_ESPERA_ARRANQUE_S") or 60.0),
            silencio_ffmpeg_max_s=float(e.get("VTSHOW_POD_SILENCIO_FFMPEG_S") or 30.0),
            reposo_s=float(e.get("VTSHOW_POD_REPOSO_S") or 8.0),
            audio_retardo_ms=_entero(e, "VTSHOW_POD_AUDIO_RETARDO_MS", 0, -1000, 2000),
            extra_chromium=tuple(_partir(e.get("VTSHOW_POD_CHROMIUM_EXTRA", ""))),
            conductor=e.get("VTSHOW_POD_CONDUCTOR") == "1",
            conductor_personaje=e.get("VTSHOW_POD_CONDUCTOR_PERSONAJE") or e.get("VTSHOW_PERSONAJE", ""),
            api_url=e.get("VTSHOW_API_URL", ""),
            conductor_token_archivo=e.get("VTSHOW_POD_CONDUCTOR_TOKEN_ARCHIVO", ""),
            conductor_audio=e.get("VTSHOW_POD_CONDUCTOR_AUDIO", ""),
            conductor_max_reinicios=_entero(e, "VTSHOW_POD_CONDUCTOR_MAX_REINICIOS", 3, 0, 20),
            conductor_esperas=e.get("VTSHOW_POD_CONDUCTOR_ESPERAS", ""),
            twitch=e.get("VTSHOW_POD_TWITCH") == "1",
            twitch_destino=texto("VTSHOW_POD_TWITCH_DESTINO", "twitch_destino"),
            twitch_clave_archivo=e.get("VTSHOW_POD_TWITCH_CLAVE_ARCHIVO", ""),
            twitch_personaje=e.get("VTSHOW_POD_TWITCH_PERSONAJE", ""),
            twitch_rele_puerto=_entero(e, "VTSHOW_POD_TWITCH_RELE_PUERTO", 1936, 1, 65535),
            twitch_token_archivo=e.get("VTSHOW_POD_TWITCH_TOKEN_ARCHIVO", ""),
            youtube=e.get("VTSHOW_POD_YOUTUBE") == "1",
            youtube_destino=texto("VTSHOW_POD_YOUTUBE_DESTINO", "youtube_destino"),
            youtube_clave_archivo=e.get("VTSHOW_POD_YOUTUBE_CLAVE_ARCHIVO", ""),
            youtube_rele_puerto=_entero(e, "VTSHOW_POD_YOUTUBE_RELE_PUERTO", 1937, 1, 65535),
            reparto_puerto=_entero(e, "VTSHOW_POD_REPARTO_PUERTO", 1938, 1, 65535),
            youtube_personaje=e.get("VTSHOW_POD_YOUTUBE_PERSONAJE", ""),
        )


def _partir(texto: str) -> list[str]:
    import shlex
    return shlex.split(texto) if texto.strip() else []


def _sin_clave(url: str) -> str:
    """Solo esquema y host: lo que viene después puede ser una clave de transmisión y no se escribe en los registros."""
    partes = urlsplit(url)
    return f"{partes.scheme}://{partes.hostname or '?'}/…"
