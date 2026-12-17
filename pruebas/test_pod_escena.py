"""La página de escena de prueba del pod: lo que el contrato con el pod le exige, comprobado sobre el texto de la página."""
import re
from pathlib import Path

import pytest

ESCENA = Path(__file__).resolve().parents[1] / "vtshow" / "pod" / "escena"
HTML = (ESCENA / "index.html").read_text("utf-8")
JS = (ESCENA / "escena.js").read_text("utf-8")


def test_no_pide_nada_a_internet():
    """El pod transmite con la red que tenga; una escena que baja fuentes o scripts de fuera falla sin avisar."""
    for texto in (HTML, JS):
        assert not re.findall(r"""(?:src|href)\s*=\s*["']?(?:https?:)?//""", texto)
        assert not re.findall(r"""(?:fetch|import|XMLHttpRequest|WebSocket)\s*\(?\s*["']https?://""", texto)
        assert "@import" not in texto and "url(http" not in texto


def test_dice_su_idioma_y_que_no_se_traduzca():
    """Sin esto, Chromium abre la burbuja «¿Traducir esta página?» y sale en el stream."""
    assert re.search(r'<html[^>]*\blang="es"', HTML)
    assert re.search(r'<meta name="google" content="notranslate">', HTML)


def test_el_lienzo_es_del_tamano_del_stream():
    assert re.search(r'<canvas id="escena" width="1280" height="720">', HTML)


def test_sin_cursor_ni_barras():
    assert "cursor: none" in HTML and "overflow: hidden" in HTML


def test_el_contrato_con_el_pod():
    for pieza in ("window.vtshow", "get listo()", "get audio()", "version:"):
        assert pieza in JS, pieza


def test_el_marcador_del_medidor_es_el_que_busca_desfase_py():
    """desfase.py recorta 64×64 arriba a la izquierda y busca un pitido de 1 kHz: si cambia uno, tiene que cambiar el otro."""
    from vtshow.pod import desfase
    assert f"fillRect(0, 0, {desfase.LADO_MARCADOR}, {desfase.LADO_MARCADOR})" in JS
    assert "frequency.value = 1000" in JS
    assert re.search(r"pulso_s", JS) and 'num("pulso_s", 2)' in JS


def test_suena_sin_que_nadie_toque_la_pagina():
    """La política de autoplay solo la salta la bandera de Chromium; la página tiene que intentar reanudar sola."""
    assert "ctx.resume()" in JS


def test_el_audio_se_puede_apagar_y_el_marcador_tambien():
    assert 'q.get("audio") !== "no"' in JS and "pulso_s" in JS


def test_viaja_con_el_paquete():
    """Si pyproject no lista los archivos de la escena, la imagen del pod se queda sin página."""
    import tomllib
    datos = tomllib.loads((ESCENA.parents[2] / "pyproject.toml").read_text("utf-8"))
    assert "escena/*" in datos["tool"]["setuptools"]["package-data"]["vtshow.pod"]
