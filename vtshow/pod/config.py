"""Configuración del pod: todo sale de variables `VTSHOW_POD_*`, con valores del hito 2 por defecto.

El destino de la transmisión tiene que ser local. Es la regla del hito: «MediaMTX como destino RTMP local
(nunca Twitch)». Una URL pública se rechaza al arrancar, antes de abrir nada, salvo que alguien lo pida
a propósito con `VTSHOW_POD_PERMITIR_REMOTO=1` — y aun así, salir (hito 7) exige que el destino sea un
servidor de ingesta de Twitch sin la clave, que la clave esté en su archivo de secretos y que el manager
haya autorizado el turno: lo valida `vtshow/pod/twitch.py`, no esto.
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
    return ip.is_loopback or ip.is_private or ip.is_link_local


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
    clave_archivo: str = ""                # la clave de Twitch, en un archivo de secretos (nunca en el destino ni en el entorno)
    autorizacion_archivo: str = ""         # el JSON de la autorización del manager (autorizar_autonomia), también en los secretos
    rele_puerto: int = 1936                # el relevo local al que transmite FFmpeg cuando el destino es Twitch (ver twitch.py)
    escena_url: str = "http://127.0.0.1:8780/"
    escena_puerto: int = 8780
    escena_dir: str = ""                   # vacío: la página mínima del paquete
    escena_cmd: tuple[str, ...] = ()       # si no está vacío, sirve la escena este programa (p. ej. el avatar web)
    chromium: str = "chromium"
    ffmpeg: str = "ffmpeg"
    ejecucion: str = "/run/vtshow"         # estado, registros y el socket de PulseAudio
    espera_arranque_s: float = 60.0        # cada pieza tiene este tiempo para estar lista
    silencio_ffmpeg_max_s: float = 30.0    # sin progreso de FFmpeg más tiempo que esto, se declara caído
    reposo_s: float = 8.0                  # tras abrir Chromium y antes de capturar: ver docs/decisiones.md, «El reposo»
    audio_retardo_ms: int = 0              # atrasa (+) o adelanta (−) el audio: corrige un desfase CONSTANTE medido
    extra_chromium: tuple[str, ...] = field(default_factory=tuple)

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
        if not 1024 <= self.rele_puerto <= 65535:
            raise ConfigPodInvalida("config_pod", f"el puerto del relevo va de 1024 a 65535, no {self.rele_puerto}")
        if self.en_twitch:                   # remoto y permitido a propósito: tiene que ser Twitch, con todo lo suyo
            from . import twitch
            twitch.validar_salida(self)

    @property
    def en_twitch(self) -> bool:
        """El destino no es el MediaMTX local: es la salida a Twitch del hito 7 (si la configuración es válida)."""
        return not es_destino_local(self.destino)

    @property
    def destino_ffmpeg(self) -> str:
        """La URL que recibe FFmpeg: el destino tal cual, o la del relevo local cuando se sale a Twitch.

        La del relevo lleva un marcador donde iría la clave, para que la clave no salga en la línea de
        comandos de FFmpeg (se ve con `ps`): ver `vtshow/pod/twitch.py`.
        """
        if not self.en_twitch:
            return self.destino
        from . import twitch
        return twitch.url_para_ffmpeg(self)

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
            clave_archivo=e.get("VTSHOW_POD_CLAVE_ARCHIVO", ""),
            autorizacion_archivo=e.get("VTSHOW_POD_AUTORIZACION_ARCHIVO", ""),
            rele_puerto=_entero(e, "VTSHOW_POD_RELE_PUERTO", 1936, 1024, 65535),
            escena_url=texto("VTSHOW_POD_ESCENA_URL", "escena_url"),
            escena_puerto=_entero(e, "VTSHOW_POD_ESCENA_PUERTO", 8780, 1024, 65535),
            escena_dir=e.get("VTSHOW_POD_ESCENA_DIR", ""),
            escena_cmd=tuple(_partir(e.get("VTSHOW_POD_ESCENA_CMD", ""))),
            chromium=texto("VTSHOW_POD_CHROMIUM", "chromium"),
            ffmpeg=texto("VTSHOW_POD_FFMPEG", "ffmpeg"),
            ejecucion=texto("VTSHOW_POD_EJECUCION", "ejecucion"),
            espera_arranque_s=float(e.get("VTSHOW_POD_ESPERA_ARRANQUE_S") or 60.0),
            silencio_ffmpeg_max_s=float(e.get("VTSHOW_POD_SILENCIO_FFMPEG_S") or 30.0),
            reposo_s=float(e.get("VTSHOW_POD_REPOSO_S") or 8.0),
            audio_retardo_ms=_entero(e, "VTSHOW_POD_AUDIO_RETARDO_MS", 0, -1000, 2000),
            extra_chromium=tuple(_partir(e.get("VTSHOW_POD_CHROMIUM_EXTRA", ""))),
        )


def _partir(texto: str) -> list[str]:
    import shlex
    return shlex.split(texto) if texto.strip() else []


def _sin_clave(url: str) -> str:
    """Solo esquema y host: lo que viene después puede ser una clave de transmisión y no se escribe en los registros."""
    partes = urlsplit(url)
    return f"{partes.scheme}://{partes.hostname or '?'}/…"
