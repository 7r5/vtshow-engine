"""El pod entero (Xvfb, PulseAudio, Chromium, FFmpeg, MediaMTX) transmitiendo las escenas web y el avatar de un personaje,
servidos por `vtshow escenas servir` y con el arte salido de carpetas montadas como en el compose de las escenas
(`despliegue/pod/compose.escenas.yaml`): personajes/ y datos/ aparte, en solo lectura. Con arte de mentiras.

Se salta si faltan los programas (los mismos de test_pod_e2e.py). El CI de la imagen hace lo mismo con la imagen
construida y Docker (`.github/workflows/pod.yml`); aquí se puede correr con

    VTSHOW_POD_E2E_MEDIAMTX=/ruta/a/mediamtx VTSHOW_CHROMIUM=/ruta/a/chrome pytest pruebas/test_pod_escenas_e2e.py
"""
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time

import httpx
import pytest

from escenas_mundo import (mundo_del_pod, pixeles, problemas_de_la_escena, problemas_del_estado_de_la_pagina,
                           webm_con_ffmpeg)
from pod_comun import posix
from test_pod_e2e import FALTA, esperar, lanzar_pod, mediamtx, puerto_libre  # noqa: F401  (mediamtx es un fixture)
from vtshow.cli import main
from vtshow.pod import desfase, medir

pytestmark = [posix, pytest.mark.skipif(bool(FALTA), reason="faltan: " + ", ".join(FALTA))]

LANZAR = "import sys; from vtshow.cli import main; sys.exit(main(sys.argv[1:]))"


@pytest.fixture(scope="module")
def mundo(tmp_path_factory):
    base = tmp_path_factory.mktemp("pod-escenas")
    return mundo_del_pod(base / "mundo", webm=webm_con_ffmpeg(base / "video.webm"))


def lanzar_con_escenas(tmp_path, destino, personajes, datos, **extra):
    """Un pod que transmite la página de `vtshow escenas servir`, como lo hace el compose de las escenas."""
    show, avatar = puerto_libre(), puerto_libre()
    comando = shlex.join([sys.executable, "-c", LANZAR, "escenas", "servir", "--personaje", "pixela",
                          "--puerto", str(show), "--puerto-avatar", str(avatar)])
    pod, cfg, env = lanzar_pod(tmp_path, destino, VTSHOW_PERSONAJES=str(personajes), VTSHOW_DATOS=str(datos),
                               VTSHOW_POD_ESCENA_CMD=comando, VTSHOW_POD_ESCENA_URL=f"http://127.0.0.1:{show}/?medir=1", **extra)
    return pod, cfg, f"http://127.0.0.1:{show}"


def transmite(cfg):
    return (medir.leer_estado_pod(cfg.ruta_estado) or {}).get("estado") == "transmitiendo"


def parar(pod):
    pod.send_signal(signal.SIGTERM)
    try:
        return pod.wait(30)
    except subprocess.TimeoutExpired:
        pod.kill()
        return None


def estado_de_la_pagina(show):
    d = httpx.get(f"{show}/v1/estado", timeout=3).json()
    return d["estado"] or {}, d["edad_ms"]


def test_el_pod_transmite_las_escenas_y_el_avatar_con_el_arte_montado_aparte(tmp_path, mediamtx, mundo):
    pod, cfg, show = lanzar_con_escenas(tmp_path, mediamtx["rtmp"], mundo.personajes, mundo.datos)
    try:
        assert esperar(lambda: transmite(cfg), 120), (tmp_path / "pod.log").read_text()[-3000:]
        assert esperar(lambda: medir.leer_mediamtx(mediamtx["api"], "escena").get("listo"), 20)
        time.sleep(8)

        # lo que dice la página (el pod no da nada por hecho): la escena del arranque, sin errores, con avatar y música
        estado, edad = estado_de_la_pagina(show)
        assert edad is not None and edad < 3000, "la página no está reportando"
        assert problemas_del_estado_de_la_pagina(estado) == []

        # lo que se ve en el stream: cada capa de la escena (imagen, video, avatar, página) y nada del navegador
        captura = tmp_path / "en-vivo.jpg"
        assert medir.capturar(cfg, captura)
        assert problemas_de_la_escena(pixeles(captura)) == []
        assert medir.esquinas_con_navegador(captura) == []

        # lo que se oye: la música del fondo no deja silencios (sin ella solo habría el pitido, cada 2 s)
        r = subprocess.run(["ffmpeg", "-v", "info", "-t", "9", "-i", mediamtx["rtmp"], "-vn", "-af", "silencedetect=n=-55dB:d=1.0",
                            "-f", "null", "-"], capture_output=True, text=True, timeout=60)
        assert "silence_start" not in r.stderr, "el stream tiene silencios de más de 1 s: la música de la escena no suena\n" + r.stderr[-800:]

        # con la marca de desfase de la escena, el pod puede medirlo
        d = desfase.medir(mediamtx["rtmp"], segundos=14)
        assert d["desfase_ms"] is not None, d
        assert abs(d["desfase_ms"]) < 400

        # y se puede cambiar de escena sin tocar el pod; el comando espera a que la página lo muestre
        assert main(["escenas", "ir", "CANTO", "--url", show, "--espera", "20"]) == 0
        time.sleep(4)                                                         # la transición y el cuadro que se apaga
        cambiada = tmp_path / "canto.jpg"
        assert medir.capturar(cfg, cambiada)
        assert problemas_de_la_escena(pixeles(cambiada), "CANTO") == [], "la escena no cambió en el stream"
        estado, _ = estado_de_la_pagina(show)
        assert estado["escena"] == "CANTO" and estado["pagina"]["errores"] == []
    finally:
        codigo = parar(pod)
    assert codigo == 0, (tmp_path / "pod.log").read_text()[-2000:]
    assert json.loads(cfg.ruta_estado.read_text())["estado"] == "detenido"
    assert not subprocess.run(["pgrep", "-f", f"Xvfb :{cfg.pantalla[1:]}"], capture_output=True).stdout.split(), "Xvfb quedó vivo"
    assert not subprocess.run(["pgrep", "-f", f"escenas servir --personaje pixela --puerto {show.rsplit(':', 1)[1]}"],
                              capture_output=True).stdout.split(), "el servidor de las escenas quedó vivo"


def test_sin_un_archivo_del_arte_el_pod_no_sale_al_aire_y_dice_cual_falta(tmp_path, mediamtx, mundo):
    datos = tmp_path / "datos-incompletos"
    shutil.copytree(mundo.datos, datos)
    (datos / "arte" / "pixela" / "escenas-prueba" / "cuadro.png").unlink()
    pod, cfg, _ = lanzar_con_escenas(tmp_path, mediamtx["rtmp"], mundo.personajes, datos)
    try:
        assert pod.wait(90) == 2, (tmp_path / "pod.log").read_text()[-2000:]            # 2 = no arrancó
    finally:
        if pod.poll() is None:
            pod.kill()
    registro = (tmp_path / "pod.log").read_text()
    assert "cuadro.png" in registro, "el pod no dice qué archivo falta"
    estado = json.loads(cfg.ruta_estado.read_text())
    assert estado["estado"] == "caido" and "cuadro.png" in estado["motivo"]
    assert not estado["servicios"].get("chromium", {}).get("pid"), "Chromium no debía abrirse con la escena a medias"
    assert not subprocess.run(["pgrep", "-f", f"Xvfb :{cfg.pantalla[1:]}"], capture_output=True).stdout.split()


def test_un_archivo_cambiado_del_arte_tampoco_sale_al_aire(tmp_path, mediamtx, mundo):
    """El manifiesto guarda el SHA-256 de cada archivo: uno distinto (otra versión, un archivo dañado) no se transmite."""
    datos = tmp_path / "datos-cambiados"
    shutil.copytree(mundo.datos, datos)
    (datos / "arte" / "pixela" / "escenas-prueba" / "fondo.png").write_bytes(b"otra cosa")
    pod, cfg, _ = lanzar_con_escenas(tmp_path, mediamtx["rtmp"], mundo.personajes, datos)
    try:
        assert pod.wait(90) == 2, (tmp_path / "pod.log").read_text()[-2000:]
    finally:
        if pod.poll() is None:
            pod.kill()
    assert "fondo.png" in json.loads(cfg.ruta_estado.read_text())["motivo"]


def test_si_el_servidor_de_las_escenas_muere_el_pod_cae_con_codigo_1(tmp_path, mediamtx, mundo):
    pod, cfg, _ = lanzar_con_escenas(tmp_path, mediamtx["rtmp"], mundo.personajes, mundo.datos)
    try:
        assert esperar(lambda: transmite(cfg), 120), (tmp_path / "pod.log").read_text()[-3000:]
        pid = medir.leer_estado_pod(cfg.ruta_estado)["servicios"]["escena"]["pid"]
        os.killpg(os.getpgid(pid), signal.SIGKILL)
        assert pod.wait(40) == 1
    finally:
        if pod.poll() is None:
            pod.kill()
    estado = json.loads(cfg.ruta_estado.read_text())
    assert estado["estado"] == "caido" and "escena se cerró" in estado["motivo"]
