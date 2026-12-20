"""El reporte del pod (#28): cada campo es una medición, y lo que no se pudo medir va en None."""
import json
import subprocess
import time

import httpx

from vtshow.pod.config import Config
from vtshow.pod.reporte import armar_reporte, leer_pagina, mediamtx_listo, medir_audio_db, pedir_escena_inicial


def _cliente(respuesta, estado=200):
    def atender(request):
        return httpx.Response(estado, json=respuesta)
    return httpx.Client(transport=httpx.MockTransport(atender), base_url="http://pod")


def test_leer_pagina_dice_la_escena_y_hace_cuanto_reporto():
    c = _cliente({"estado": {"escena": "YA COMENZAMOS", "listo": True}, "edad_ms": 250})
    assert leer_pagina("http://pod", c) == {"pagina_ms": 250, "escena": "YA COMENZAMOS"}


def _cliente_escenas(escena_actual, ordenes):
    def atender(request):
        if request.url.path == "/escenario.json":
            return httpx.Response(200, json={"inicial": "YA COMENZAMOS"})
        if request.url.path == "/v1/estado":
            return httpx.Response(200, json={"estado": {"escena": escena_actual}, "edad_ms": 100})
        if request.url.path == "/v1/ordenes":
            ordenes.append(json.loads(request.content))
            return httpx.Response(200, json={"seq": 1})
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(atender), base_url="http://pod")


def test_pedir_escena_inicial_la_pide_si_la_pagina_quedo_en_la_despedida():
    """El cierre anterior dejó la página en «GRACIAS»: se pide la inicial antes del preflight."""
    ordenes = []
    assert pedir_escena_inicial("http://pod", _cliente_escenas("GRACIAS", ordenes)) is True
    assert ordenes == [{"tipo": "escena", "nombre": "YA COMENZAMOS"}]


def test_pedir_escena_inicial_no_pide_nada_si_ya_esta_en_la_inicial():
    ordenes = []
    assert pedir_escena_inicial("http://pod", _cliente_escenas("YA COMENZAMOS", ordenes)) is True
    assert ordenes == []


def test_leer_pagina_sin_respuesta_no_inventa_nada():
    def atender(request):
        raise httpx.ConnectError("sin página", request=request)
    c = httpx.Client(transport=httpx.MockTransport(atender), base_url="http://pod")
    assert leer_pagina("http://pod", c) == {"pagina_ms": None, "escena": None}


class _Resultado:
    def __init__(self, stderr):
        self.stderr = stderr


def test_medir_audio_db_lee_el_maximo_de_volumedetect():
    r = medir_audio_db("rtmp://mediamtx:1935/escena",
                       correr=lambda argv, **kw: _Resultado("[Parsed_volumedetect_0] max_volume: -13.2 dB"))
    assert r == -13.2


def test_medir_audio_db_el_silencio_digital_es_el_piso():
    r = medir_audio_db("rtmp://mediamtx:1935/escena",
                       correr=lambda argv, **kw: _Resultado("max_volume: -inf dB"))
    assert r == -120.0


def test_medir_audio_db_sin_medicion_regresa_none():
    assert medir_audio_db("rtmp://x", correr=lambda argv, **kw: _Resultado("otra cosa")) is None

    def explota(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 18)
    assert medir_audio_db("rtmp://x", correr=explota) is None


def test_mediamtx_listo_segun_su_puerto():
    class _Sock:
        def close(self):
            pass
    assert mediamtx_listo("rtmp://mediamtx:1935/escena", conectar=lambda dir, timeout: _Sock()) is True

    def cerrado(dir, timeout):
        raise OSError("rechazado")
    assert mediamtx_listo("rtmp://mediamtx:1935/escena", conectar=cerrado) is False


def test_armar_reporte_junta_las_mediciones(tmp_path):
    ahora = time.time()
    cfg = Config(ejecucion=str(tmp_path))
    cfg.ruta_estado.write_text(json.dumps(
        {"estado": "transmitiendo", "actualizado_epoch": ahora, "ffmpeg_actualizado_epoch": ahora,
         "ffmpeg": {"frame": "900"}}), encoding="utf-8")

    class _Sock:
        def close(self):
            pass
    r = armar_reporte(cfg, url_escenas="http://pod",
                      cliente=_cliente({"estado": {"escena": "YA COMENZAMOS"}, "edad_ms": 90}),
                      correr=lambda argv, **kw: _Resultado("max_volume: -20.5 dB"),
                      conectar=lambda dir, timeout: _Sock())
    assert r == {"pagina_ms": 90, "escena": "YA COMENZAMOS", "audio_db": -20.5,
                 "mediamtx": True, "ffmpeg": True}


def test_armar_reporte_sin_estado_del_supervisor_dice_ffmpeg_no(tmp_path):
    cfg = Config(ejecucion=str(tmp_path))  # sin pod.json: el supervisor no está

    class _Sock:
        def close(self):
            pass
    r = armar_reporte(cfg, url_escenas="http://pod",
                      cliente=_cliente({"estado": {"escena": "X"}, "edad_ms": 1}),
                      correr=lambda argv, **kw: _Resultado("max_volume: -20.5 dB"),
                      conectar=lambda dir, timeout: _Sock())
    assert r["ffmpeg"] is False
