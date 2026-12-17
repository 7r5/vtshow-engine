"""El pod entero con programas de verdad (Xvfb, PulseAudio, Chromium, FFmpeg) contra un MediaMTX local.

Se salta si no están: en el CI corre dentro de la imagen del pod (.github/workflows/pod.yml) y aquí se puede correr con

    VTSHOW_POD_E2E_MEDIAMTX=/ruta/a/mediamtx VTSHOW_CHROMIUM=/ruta/a/chrome pytest pruebas/test_pod_e2e.py

(con xvfb, pulseaudio y ffmpeg instalados). Tarda un minuto: arranca el pod, lo mira transmitir y lo apaga.
"""
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from pod_comun import posix
from vtshow.pod import desfase, medir
from vtshow.pod.config import Config

MEDIAMTX = os.environ.get("VTSHOW_POD_E2E_MEDIAMTX") or shutil.which("mediamtx")
CHROMIUM = os.environ.get("VTSHOW_CHROMIUM") or shutil.which("chromium") or shutil.which("chromium-browser")
FALTA = [n for n, ok in (("mediamtx", MEDIAMTX), ("chromium", CHROMIUM), ("Xvfb", shutil.which("Xvfb")),
                         ("pulseaudio", shutil.which("pulseaudio")), ("ffmpeg", shutil.which("ffmpeg"))) if not ok]
pytestmark = [posix, pytest.mark.skipif(bool(FALTA), reason="faltan: " + ", ".join(FALTA))]
RAIZ = Path(__file__).resolve().parents[1]


def puerto_libre():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def esperar(condicion, limite, paso=0.5):
    fin = time.time() + limite
    while time.time() < fin:
        if condicion():
            return True
        time.sleep(paso)
    return False


@pytest.fixture
def mediamtx(tmp_path):
    rtmp, api = puerto_libre(), puerto_libre()
    texto = (RAIZ / "despliegue/pod/mediamtx.yml").read_text()
    texto = texto.replace(":1935", f":{rtmp}").replace(":9997", f":{api}")
    conf = tmp_path / "mediamtx.yml"
    conf.write_text(texto)
    p = subprocess.Popen([MEDIAMTX, str(conf)], stdout=open(tmp_path / "mtx.log", "w"), stderr=subprocess.STDOUT)
    assert esperar(lambda: _acepta(api), 10), (tmp_path / "mtx.log").read_text()
    yield {"rtmp": f"rtmp://127.0.0.1:{rtmp}/escena", "api": f"http://127.0.0.1:{api}"}
    p.terminate(); p.wait(10)


def _acepta(puerto):
    try:
        with socket.create_connection(("127.0.0.1", puerto), timeout=0.5):
            return True
    except OSError:
        return False


def lanzar_pod(tmp_path, destino, **extra):
    env = {**os.environ, "VTSHOW_POD_DESTINO": destino, "VTSHOW_POD_EJECUCION": str(tmp_path / "run"), "VTSHOW_POD_CHROMIUM": CHROMIUM,
           "VTSHOW_POD_PANTALLA": f":{90 + os.getpid() % 9}", "VTSHOW_POD_ESCENA_PUERTO": str(puerto_libre()),
           "VTSHOW_POD_ESCENA_URL": "", "VTSHOW_POD_REPOSO_S": "3", **extra}
    if not extra.get("VTSHOW_POD_ESCENA_URL"):                      # la de la página de prueba del pod, salvo que se pida otra
        env["VTSHOW_POD_ESCENA_URL"] = f"http://127.0.0.1:{env['VTSHOW_POD_ESCENA_PUERTO']}/"
    log = open(tmp_path / "pod.log", "w")
    p = subprocess.Popen([sys.executable, "-c", "import sys; from vtshow.cli import main; sys.exit(main(sys.argv[1:]))", "pod", "servir"],
                         env=env, stdout=log, stderr=subprocess.STDOUT, cwd=RAIZ)
    return p, Config.desde_entorno(env), env


def test_el_pod_transmite_con_el_perfil_pedido_y_se_apaga_limpio(tmp_path, mediamtx):
    pod, cfg, env = lanzar_pod(tmp_path, mediamtx["rtmp"])
    try:
        def transmite():
            d = medir.leer_estado_pod(cfg.ruta_estado)
            return bool(d) and d.get("estado") == "transmitiendo"
        assert esperar(transmite, 90), (tmp_path / "pod.log").read_text()[-2000:]
        assert esperar(lambda: medir.leer_mediamtx(mediamtx["api"], "escena").get("listo"), 20)
        time.sleep(8)

        # lo que ve quien abre el stream
        sonda = medir.sonda_ffprobe(mediamtx["rtmp"], ventana_s=8)
        assert sonda["ok"], sonda
        assert (sonda["video"]["codec"], sonda["video"]["ancho"], sonda["video"]["alto"]) == ("h264", 1280, 720)
        assert abs(sonda["video"]["fps"] - 30) < 1.5
        assert sonda["audio"]["codec"] == "aac" and sonda["audio"]["frecuencia"] == 48000
        assert sonda["claves_s"] and all(abs(c - 2.0) < 0.15 for c in sonda["claves_s"]), sonda["claves_s"]

        # el audio de la escena realmente llega, y el desfase se puede medir
        r = desfase.medir(mediamtx["rtmp"], segundos=14)
        assert r["desfase_ms"] is not None, r
        assert abs(r["desfase_ms"]) < 400                                  # sin ajuste fino; el criterio del hito es otra cosa

        # el estado del pod y la salud
        d = medir.leer_estado_pod(cfg.ruta_estado)
        assert int(d["ffmpeg"]["frame"]) > 100
        from vtshow.pod.arranque import salud
        assert salud(cfg)[0]

        # sin ventanas del navegador en el stream: las esquinas de una captura son de la escena, no de Chromium
        assert medir.capturar(cfg, tmp_path / "c.jpg")
    finally:
        pod.send_signal(signal.SIGTERM)
        try:
            codigo = pod.wait(30)
        except subprocess.TimeoutExpired:
            pod.kill(); codigo = None
    assert codigo == 0, (tmp_path / "pod.log").read_text()[-2000:]
    assert json.loads(cfg.ruta_estado.read_text())["estado"] == "detenido"
    leftovers = subprocess.run(["pgrep", "-f", f"Xvfb :{cfg.pantalla[1:]}"], capture_output=True).stdout.split()
    assert not leftovers, "Xvfb quedó vivo"


def test_si_chromium_muere_el_pod_cae_con_codigo_1(tmp_path, mediamtx):
    pod, cfg, env = lanzar_pod(tmp_path, mediamtx["rtmp"])
    try:
        assert esperar(lambda: (medir.leer_estado_pod(cfg.ruta_estado) or {}).get("estado") == "transmitiendo", 90), \
            (tmp_path / "pod.log").read_text()[-2000:]
        pid = medir.leer_estado_pod(cfg.ruta_estado)["servicios"]["chromium"]["pid"]
        os.killpg(os.getpgid(pid), signal.SIGKILL)
        assert pod.wait(40) == 1
    finally:
        if pod.poll() is None:
            pod.kill()
    assert json.loads(cfg.ruta_estado.read_text())["estado"] == "caido"
    assert not subprocess.run(["pgrep", "-f", f"Xvfb :{cfg.pantalla[1:]}"], capture_output=True).stdout.split()


def test_un_destino_que_no_es_local_ni_arranca(tmp_path):
    env = {**os.environ, "VTSHOW_POD_DESTINO": "rtmp://live.twitch.tv/app/live_123_secretisima", "VTSHOW_POD_EJECUCION": str(tmp_path / "run")}
    r = subprocess.run([sys.executable, "-c", "import sys; from vtshow.cli import main; sys.exit(main(sys.argv[1:]))", "pod", "servir"],
                       env=env, capture_output=True, text=True, cwd=RAIZ, timeout=30)
    assert r.returncode == 3
    assert "live_123" not in r.stdout + r.stderr, "la clave de transmisión se escribió en un registro"
    assert "twitch" in (r.stdout + r.stderr).lower() or "no es local" in r.stdout + r.stderr


PAGINA_EN_ESPANOL_SIN_LA_META = """<!doctype html>
<html lang="es"><head><meta charset="utf-8"><title>escena en español</title>
<style>html,body{margin:0;height:100%;background:#101018;color:#9a9ab0;font:28px sans-serif}</style></head>
<body><p style="margin:200px 0 0 40px;width:600px">Esta página está en español y no trae ninguna marca para que el navegador no la traduzca,
igual que la del avatar web. Chromium con la interfaz en inglés ofrece traducirla: no debe salir nada encima.
Aquí va un poco más de texto en español para que la detección de idioma no tenga dudas: la escena de prueba de la
tarde, la música de la noche, los saludos del chat y las canciones que pide la gente.</p></body></html>
"""


def test_una_pagina_en_espanol_sin_la_meta_no_abre_la_burbuja_de_traducir(tmp_path, mediamtx):
    """Regresión: con la página del avatar web (sin la meta) salió «Spanish | English · Choose Language to Translate to»
    en el stream aunque Chromium llevaba --disable-features=Translate. Lo apaga el perfil que escribe el pod."""
    escena = tmp_path / "escena"
    escena.mkdir()
    (escena / "index.html").write_text(PAGINA_EN_ESPANOL_SIN_LA_META, "utf-8")
    pod, cfg, env = lanzar_pod(tmp_path, mediamtx["rtmp"], VTSHOW_POD_ESCENA_DIR=str(escena))
    try:
        assert esperar(lambda: (medir.leer_estado_pod(cfg.ruta_estado) or {}).get("estado") == "transmitiendo", 90), \
            (tmp_path / "pod.log").read_text()[-2000:]
        time.sleep(10)                                          # la burbuja sale unos segundos después de cargar
        captura = tmp_path / "c.jpg"
        assert medir.capturar(cfg, captura)
        assert medir.esquinas_con_navegador(captura) == [], "algo claro del navegador en una esquina: ¿la burbuja de traducir?"
    finally:
        pod.send_signal(signal.SIGTERM)
        try:
            pod.wait(30)
        except subprocess.TimeoutExpired:
            pod.kill()
