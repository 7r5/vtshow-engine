"""La línea exacta de cada programa del pod: el perfil de codificación del hito 2 y lo que Chromium necesita."""
from vtshow.pod import comandos as cmd
from vtshow.pod.config import Config


def opcion(argv, clave, desde=0):
    assert clave in argv[desde:], f"a la línea de comandos le falta {clave}"
    return argv[argv.index(clave, desde) + 1]


def verificar_perfil_de_codificacion(c=None):
    c = c or Config()
    a = cmd.argv_ffmpeg(c)
    assert opcion(a, "-framerate") == "30" and opcion(a, "-video_size") == "1280x720"
    assert opcion(a, "-c:v") == "libx264" and opcion(a, "-preset") == "veryfast"
    assert opcion(a, "-b:v") == opcion(a, "-minrate") == opcion(a, "-maxrate") == "3000k"      # constantes
    assert opcion(a, "-bufsize") == "6000k"
    assert opcion(a, "-g") == opcion(a, "-keyint_min") == "60"                                   # un fotograma clave cada 2 s
    assert opcion(a, "-sc_threshold") == "0"                                                     # sin claves extra por cambio de escena
    assert opcion(a, "-fps_mode") == "cfr" and opcion(a, "-r") == "30"
    assert opcion(a, "-x264-params") == "nal-hrd=cbr"
    assert opcion(a, "-c:a") == "aac" and opcion(a, "-ar", a.index("-c:a")) == "48000"
    assert a[-1] == c.destino and opcion(a, "-f", len(a) - 6) == "flv"


def test_el_perfil_de_codificacion_es_el_del_documento():
    verificar_perfil_de_codificacion()


def test_el_fotograma_clave_sigue_a_los_fps_y_al_intervalo():
    a = cmd.argv_ffmpeg(Config(fps=60, clave_cada_s=2, kbps=6000))
    assert opcion(a, "-g") == "120" and opcion(a, "-b:v") == "6000k" and opcion(a, "-bufsize") == "12000k"


def verificar_captura_de_pantalla_y_sumidero(c=None):
    c = c or Config()
    a = cmd.argv_ffmpeg(c)
    assert opcion(a, "-i", a.index("x11grab")) == ":99.0"
    assert opcion(a, "-i", a.index("pulse")) == "escena.monitor"            # el monitor del sumidero virtual, no un micrófono
    assert "-draw_mouse" in a and opcion(a, "-draw_mouse") == "0"
    assert opcion(a, "-progress") == "pipe:1"                                 # el progreso que lee el supervisor


def test_captura_la_pantalla_virtual_y_el_monitor_del_sumidero():
    verificar_captura_de_pantalla_y_sumidero()


def test_el_retardo_del_audio_solo_aparece_si_se_pide():
    assert "-itsoffset" not in cmd.argv_ffmpeg(Config())
    a = cmd.argv_ffmpeg(Config(audio_retardo_ms=120))
    assert opcion(a, "-itsoffset") == "0.12" and a.index("-itsoffset") < a.index("pulse") < a.index("escena.monitor")
    assert opcion(cmd.argv_ffmpeg(Config(audio_retardo_ms=-80)), "-itsoffset") == "-0.08"


def verificar_chromium_suena_solo_y_sin_navegador(c=None):
    c = c or Config()
    a = cmd.argv_chromium(c)
    assert "--autoplay-policy=no-user-gesture-required" in a                  # sin esto la escena es muda: nadie hace clic
    assert "--kiosk" in a and f"--app={c.escena_url}" in a and "--no-sandbox" in a
    assert "--window-size=1280,720" in a and "--force-device-scale-factor=1" in a
    assert not any(x.startswith("--mute-audio") for x in a)                  # «--mute-audio=false» también silencia
    assert "--lang=es-MX" in a and any(x.startswith("--disable-features=") and "Translate" in x for x in a)


def test_chromium_arranca_en_kiosco_con_audio_y_sin_avisos():
    verificar_chromium_suena_solo_y_sin_navegador()


def test_xvfb_pulseaudio_y_la_escena():
    c = Config()
    assert cmd.argv_xvfb(c)[:4] == ["Xvfb", ":99", "-screen", "0"] and "1280x720x24" in cmd.argv_xvfb(c) and "tcp" in cmd.argv_xvfb(c)
    p = cmd.argv_pulseaudio(c)
    assert "-n" in p and "--daemonize=no" in p and any(cmd.socket_pulse(c) in x for x in p)
    assert cmd.entorno_pulse(c)["PULSE_SERVER"] == f"unix:{cmd.socket_pulse(c)}"
    s = cmd.argv_crear_sumidero(c)
    assert s[:3] == ["pactl", "load-module", "module-null-sink"] and "sink_name=escena" in s
    e = cmd.argv_servidor_escena(c, "/x")
    assert opcion(e, "--bind") == "127.0.0.1" and opcion(e, "--directory") == "/x"       # la escena no sale del contenedor


# ── FFmpeg sin páginas enormes (issue #15) ───────────────────────────

def verificar_ffmpeg_sin_thp():
    """En Linux el pod lanza FFmpeg por `vtshow.pod.sin_thp`, con la línea de FFmpeg intacta detrás."""
    import sys
    c = Config()
    a = cmd.argv_ffmpeg_pod(c)
    if sys.platform.startswith("linux"):
        assert a[:4] == [sys.executable, "-m", "vtshow.pod.sin_thp", "--"], f"FFmpeg arranca con THP: {a[:4]}"
        assert a[4:] == cmd.argv_ffmpeg(c)
    else:
        assert a == cmd.argv_ffmpeg(c)


def test_ffmpeg_arranca_sin_paginas_enormes():
    verificar_ffmpeg_sin_thp()


def test_ffmpeg_con_paginas_enormes_solo_a_proposito():
    assert cmd.argv_ffmpeg_pod(Config(ffmpeg_sin_thp=False)) == cmd.argv_ffmpeg(Config())
