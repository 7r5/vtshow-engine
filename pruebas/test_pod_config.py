"""Configuración del pod y la regla de que el destino sea local (nunca Twitch)."""
import pytest

from vtshow.pod.config import Config, ConfigPodInvalida, es_destino_local

LOCALES = ["rtmp://mediamtx:1935/escena", "rtmp://127.0.0.1:1935/escena", "rtmp://localhost/x",
           "rtmp://192.168.1.50:1935/escena", "rtmp://10.0.0.7/escena", "rtmp://172.18.0.2:1935/escena",
           "rtmp://host.docker.internal:1935/escena", "rtmp://[::1]:1935/escena",
           "rtmp://100.84.97.64:1935/escena", "rtmp://100.64.0.1/escena", "rtmp://100.127.255.254/escena"]
REMOTOS = ["rtmp://live.twitch.tv/app/live_123456_secreto", "rtmp://live-mia.twitch.tv/app/x",
           "rtmps://live.twitch.tv:443/app/live_1_x", "rtmp://8.8.8.8/x", "rtmp://a.contribute.live-video.net/app/x",
           "rtmp://a.rtmp.youtube.com/live2/clave", "rtmp://", "http://mediamtx/escena", "mediamtx:1935/escena", "",
           "rtmp://mediamtx.example.com/escena", "rtmp://100.128.0.1/escena", "rtmp://100.63.255.255/escena"]


def verificar_destino_local_o_nunca():
    for url in LOCALES:
        assert es_destino_local(url), url
        Config(destino=url)                                  # no levanta nada
    for url in REMOTOS:
        assert not es_destino_local(url), url
        with pytest.raises(ConfigPodInvalida) as e:
            Config(destino=url)
        assert e.value.codigo == "destino_no_local"


def test_el_destino_solo_puede_ser_local():
    verificar_destino_local_o_nunca()


def verificar_el_error_no_filtra_la_clave():
    with pytest.raises(ConfigPodInvalida) as e:
        Config(destino="rtmp://live.twitch.tv/app/live_123456_SECRETO")
    assert "SECRETO" not in str(e.value) and "live_123456" not in str(e.value)
    assert "live.twitch.tv" in str(e.value)


def test_el_error_del_destino_no_escribe_la_clave_de_transmision():
    verificar_el_error_no_filtra_la_clave()


def test_el_remoto_solo_se_permite_a_proposito():
    c = Config(destino="rtmp://live.twitch.tv/app/clave", permitir_remoto=True)
    assert c.destino.endswith("clave")
    assert Config.desde_entorno({"VTSHOW_POD_DESTINO": "rtmp://live.twitch.tv/app/c", "VTSHOW_POD_PERMITIR_REMOTO": "1"}).permitir_remoto
    with pytest.raises(ConfigPodInvalida):
        Config.desde_entorno({"VTSHOW_POD_DESTINO": "rtmp://live.twitch.tv/app/c", "VTSHOW_POD_PERMITIR_REMOTO": "0"})


def test_valores_del_hito_por_defecto():
    c = Config.desde_entorno({})
    assert (c.ancho, c.alto, c.fps, c.kbps, c.clave_cada_s, c.preset) == (1280, 720, 30, 3000, 2, "veryfast")
    assert c.fotogramas_por_clave == 60 and c.tam == "1280x720" and c.monitor == "escena.monitor"
    assert c.destino == "rtmp://mediamtx:1935/escena" and c.reposo_s == 8.0 and c.audio_retardo_ms == 0
    assert c.ffmpeg_sin_thp is True                      # FFmpeg sin páginas enormes (issue #15)


def test_las_paginas_enormes_de_ffmpeg_solo_vuelven_a_proposito():
    assert Config.desde_entorno({"VTSHOW_POD_FFMPEG_THP": "1"}).ffmpeg_sin_thp is False
    assert Config.desde_entorno({"VTSHOW_POD_FFMPEG_THP": "0"}).ffmpeg_sin_thp is True


def test_todo_se_puede_ajustar_por_el_entorno():
    c = Config.desde_entorno({"VTSHOW_POD_FPS": "60", "VTSHOW_POD_KBPS": "6000", "VTSHOW_POD_ANCHO": "1920", "VTSHOW_POD_ALTO": "1080",
                              "VTSHOW_POD_PRESET": "superfast", "VTSHOW_POD_AUDIO_RETARDO_MS": "120",
                              "VTSHOW_POD_ESCENA_URL": "http://127.0.0.1:8772/", "VTSHOW_POD_ESCENA_CMD": "vtshow avatar --personaje x",
                              "VTSHOW_POD_CHROMIUM_EXTRA": "--foo --bar=1"})
    assert (c.fps, c.kbps, c.ancho, c.alto, c.preset, c.audio_retardo_ms) == (60, 6000, 1920, 1080, "superfast", 120)
    assert c.escena_cmd == ("vtshow", "avatar", "--personaje", "x") and c.extra_chromium == ("--foo", "--bar=1")


@pytest.mark.parametrize("entorno", [{"VTSHOW_POD_FPS": "0"}, {"VTSHOW_POD_FPS": "abc"}, {"VTSHOW_POD_FPS": "61"},
                                     {"VTSHOW_POD_ANCHO": "1281"}, {"VTSHOW_POD_KBPS": "5"}, {"VTSHOW_POD_PANTALLA": "99"},
                                     {"VTSHOW_POD_AUDIO_RETARDO_MS": "5000"}, {"VTSHOW_POD_CLAVE_CADA_S": "0"}])
def test_una_configuracion_absurda_no_arranca(entorno):
    with pytest.raises(ConfigPodInvalida):
        Config.desde_entorno(entorno)
