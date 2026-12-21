"""La línea exacta de cada programa del pod, como funciones puras (se prueban sin arrancar nada).

El perfil de codificación del hito 2: 1280×720 a 30 fps, x264 `veryfast`, 3 000 kbps constantes y un
fotograma clave cada 2 s (Twitch pide ese intervalo). Lo demás se ajusta con la medición.
"""
from __future__ import annotations

from pathlib import Path
import sys

from .config import Config


def argv_xvfb(c: Config) -> list[str]:
    # -noreset: la pantalla no se destruye al cerrar el último cliente. -nolisten tcp: solo el socket local.
    return ["Xvfb", c.pantalla, "-screen", "0", f"{c.ancho}x{c.alto}x24", "-nolisten", "tcp", "-noreset"]


def socket_pulse(c: Config) -> str:
    return str(Path(c.ejecucion) / "pulse" / "native")


def entorno_pulse(c: Config) -> dict[str, str]:
    """Lo que necesita cualquier cliente de PulseAudio (Chromium, FFmpeg, pactl) para hablar con el nuestro."""
    return {"PULSE_SERVER": f"unix:{socket_pulse(c)}", "XDG_RUNTIME_DIR": str(Path(c.ejecucion) / "xdg")}


def argv_pulseaudio(c: Config) -> list[str]:
    # -n: sin la configuración de escritorio (nada de detección de tarjetas, de bluetooth ni de D-Bus). Solo el
    # socket; el sumidero virtual lo crea el código (crear_sumidero), no un archivo de configuración.
    return ["pulseaudio", "-n", "--daemonize=no", "--exit-idle-time=-1", "--log-target=stderr", "--use-pid-file=no",
            "--realtime=no", "--high-priority=no", "-L",
            f"module-native-protocol-unix auth-anonymous=1 socket={socket_pulse(c)}"]


def argv_crear_sumidero(c: Config) -> list[str]:
    return ["pactl", "load-module", "module-null-sink", f"sink_name={c.sumidero}", "rate=48000", "channels=2",
            "format=s16le", f"sink_properties=device.description={c.sumidero}"]


def argv_servidor_escena(c: Config, carpeta: str) -> list[str]:
    """La página mínima: un servidor de archivos solo en 127.0.0.1 (nada de la escena sale del contenedor)."""
    return ["python", "-m", "http.server", str(c.escena_puerto), "--bind", "127.0.0.1", "--directory", carpeta]


def argv_chromium(c: Config) -> list[str]:
    return [
        c.chromium,
        # Dentro de un contenedor no hay espacios de nombres de usuario para el sandbox de Chromium. Aquí solo se
        # abre la página de escena propia (127.0.0.1), nunca la web.
        "--no-sandbox",
        "--kiosk", f"--app={c.escena_url}",
        "--window-position=0,0", f"--window-size={c.ancho},{c.alto}",
        "--force-device-scale-factor=1",
        # La voz, la música y los pitidos de prueba suenan solos: nadie hace clic en la página.
        "--autoplay-policy=no-user-gesture-required",
        f"--user-data-dir={c.ejecucion}/chromium",
        # Nada del navegador puede aparecer encima de la escena: lo que se ve en pantalla es lo que sale al aire.
        # (El aviso de «traducir esta página» salió en la primera prueba: por eso el idioma y estas banderas.)
        "--lang=es-MX", "--accept-lang=es-MX,es",
        "--no-first-run", "--no-default-browser-check", "--noerrdialogs", "--disable-infobars",
        "--disable-session-crashed-bubble", "--disable-translate", "--disable-sync", "--disable-notifications",
        "--disable-background-networking", "--disable-component-update", "--disable-domain-reliability",
        "--disable-features=Translate,TranslateUI,MediaRouter,OptimizationHints,AutofillServerCommunication,"
        "PasswordManagerOnboarding",
        "--metrics-recording-only", "--password-store=basic", "--use-mock-keychain",
        "--disable-gpu",                      # no hay GPU en Xvfb: dibuja el procesador, y eso es lo que se mide
        "--disable-dev-shm-usage",            # /dev/shm de Docker es chico; que use /tmp
        "--hide-scrollbars",
        *c.extra_chromium,
    ]


def preferencias_chromium(c: Config) -> dict:
    """El perfil de Chromium con el que arranca el pod (se escribe en `<user-data-dir>/Default/Preferences`).

    Las banderas no bastan: con una página en español y la interfaz del navegador en inglés, Chromium abre su burbuja
    «Spanish | English · Choose Language to Translate to» aunque se pase `--disable-features=Translate` (se vio con la
    página del avatar web, que no trae `<meta name="google" content="notranslate">`). La preferencia sí la apaga, y por
    si acaso el español queda como idioma que nunca se ofrece traducir.
    """
    return {"translate": {"enabled": False}, "translate_blocked_languages": ["es"],
            "intl": {"accept_languages": "es-MX,es"}, "profile": {"exit_type": "Normal", "exited_cleanly": True},
            "browser": {"has_seen_welcome_page": True}}


def argv_captura_pantalla(c: Config, *, destino: str | None = None) -> list[str]:
    """Un solo fotograma de la pantalla virtual: a un archivo (JPEG) o, sin destino, gris crudo a la salida estándar."""
    base = [c.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "x11grab", "-draw_mouse", "0",
            "-video_size", c.tam, "-i", f"{c.pantalla}.0", "-frames:v", "1"]
    if destino:
        return base + ["-q:v", "5", "-y", destino]
    return base + ["-pix_fmt", "gray", "-f", "rawvideo", "-"]


def argv_sin_thp(argv: list[str]) -> list[str]:
    """`argv` lanzado con las páginas enormes (THP) apagadas: ver `vtshow.pod.sin_thp` y el issue #15."""
    return [sys.executable, "-m", "vtshow.pod.sin_thp", "--", *argv]


def argv_ffmpeg_pod(c: Config) -> list[str]:
    """El comando con el que el pod lanza FFmpeg: sin THP salvo que `ffmpeg_sin_thp` esté apagado
    (`VTSHOW_POD_FFMPEG_THP=1`, solo para medir el «antes»). La marca es de Linux: en otro sistema
    no hay THP que apagar y FFmpeg arranca tal cual."""
    a = argv_ffmpeg(c)
    return argv_sin_thp(a) if c.ffmpeg_sin_thp and sys.platform.startswith("linux") else a


def argv_ffmpeg(c: Config) -> list[str]:
    """Captura la pantalla y el sumidero virtual, codifica con x264 por CPU y manda FLV al destino.

    `-fps_mode cfr` mantiene 30 fotogramas por segundo exactos: si la captura se atrasa, FFmpeg duplica o
    descarta, y lo cuenta (`dup_frames`, `drop_frames`): de ahí sale lo de «fotogramas perdidos o retrasados».
    `-progress pipe:1` lo entrega en un formato que no cambia entre versiones.
    """
    g = c.fotogramas_por_clave
    kbps = f"{c.kbps}k"
    return [
        c.ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostdin", "-nostats",
        "-progress", "pipe:1", "-stats_period", "5",
        "-f", "x11grab", "-draw_mouse", "0", "-framerate", str(c.fps), "-video_size", c.tam,
        "-thread_queue_size", "512", "-i", f"{c.pantalla}.0",
        *(["-itsoffset", f"{c.audio_retardo_ms / 1000:g}"] if c.audio_retardo_ms else []),
        "-f", "pulse", "-thread_queue_size", "1024", "-ac", "2", "-ar", "48000", "-i", c.monitor,
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "libx264", "-preset", c.preset, "-pix_fmt", "yuv420p",
        "-b:v", kbps, "-minrate", kbps, "-maxrate", kbps, "-bufsize", f"{c.kbps * 2}k",
        "-x264-params", "nal-hrd=cbr",
        "-g", str(g), "-keyint_min", str(g), "-sc_threshold", "0",
        "-fps_mode", "cfr", "-r", str(c.fps),
        "-c:a", "aac", "-b:a", f"{c.audio_kbps}k", "-ar", "48000", "-ac", "2",
        "-f", "flv", "-flvflags", "no_duration_filesize", c.destino_efectivo,
    ]
