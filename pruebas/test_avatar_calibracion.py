"""La calibración de la boca (issue #20): el desfase guía↔mezcla y la simulación de umbrales.

El desfase se prueba con audios sintéticos con un retardo CONOCIDO: si la mezcla es la guía corrida
+40 ms, la medición tiene que decir +40 (y el adelanto sugerido, −40). La `Boca` de Python es el
espejo de la de `web/motor.js`: sus casos son los mismos que los de `pruebas/avatar/motor.test.mjs`,
con los mismos números.
"""
from __future__ import annotations

import math
import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest

from vtshow.avatar.calibracion import (FRECUENCIA, calibrar_cancion, estadisticas, medir_desfase,
                                       simular_boca)

HAY_FFMPEG = shutil.which("ffmpeg") is not None


# ── audios sintéticos ────────────────────────────────────────────────────────

def _voz_sintetica(segundos: float = 7.0) -> np.ndarray:
    """Silencio con tres ráfagas de tono (los «arranques de voz»), siempre en los mismos sitios."""
    x = np.zeros(round(FRECUENCIA * segundos), dtype=np.float64)
    for desde, hasta in ((1.0, 1.8), (3.0, 3.9), (5.2, 6.1)):
        i, j = round(desde * FRECUENCIA), round(hasta * FRECUENCIA)
        t = np.arange(j - i) / FRECUENCIA
        x[i:j] = 0.5 * np.sin(2 * math.pi * 220 * t) * (0.7 + 0.3 * np.sin(2 * math.pi * 3 * t))
    return x


def _retrasar(x: np.ndarray, ms: float) -> np.ndarray:
    n = round(ms * FRECUENCIA / 1000)
    if n >= 0:
        return np.concatenate([np.zeros(n), x])[:len(x)]
    return np.concatenate([x[-n:], np.zeros(-n)])


def _escribir_wav(ruta: Path, x: np.ndarray) -> None:
    datos = np.clip(np.rint(x * 32768), -32768, 32767).astype("<i2").tobytes()
    with wave.open(str(ruta), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(FRECUENCIA)
        w.writeframes(datos)


def _escribir_mp3(ruta: Path, x: np.ndarray, tmp: Path) -> None:
    wav = tmp / "previo.wav"
    _escribir_wav(wav, x)
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(wav), "-codec:a", "libmp3lame",
                        "-b:a", "128k", "-ar", str(FRECUENCIA), str(ruta)],
                       capture_output=True, timeout=60)
    assert r.returncode == 0, r.stderr.decode(errors="replace")


# ── el desfase ───────────────────────────────────────────────────────────────

def test_desfase_mezcla_retrasada():
    guia = _voz_sintetica()
    d = medir_desfase(guia, _retrasar(guia, 40))
    assert d.ms == pytest.approx(40, abs=8), f"la mezcla corrida +40 ms se midió {d.ms:.1f}"
    assert d.adelanto_sugerido_ms == -round(d.ms)


def test_desfase_cero():
    guia = _voz_sintetica()
    d = medir_desfase(guia, guia.copy())
    assert abs(d.ms) <= 8


def test_desfase_mezcla_adelantada():
    guia = _voz_sintetica()
    d = medir_desfase(guia, _retrasar(guia, -30))
    assert d.ms == pytest.approx(-30, abs=8), "si la mezcla suena ANTES, el desfase es negativo"


@pytest.mark.skipif(not HAY_FFMPEG, reason="sin ffmpeg no hay MP3 que medir")
def test_calibrar_cancion_sintetica(tmp_path):
    guia = _voz_sintetica()
    ruta_guia = tmp_path / "guia.wav"
    ruta_mezcla = tmp_path / "mezcla.mp3"
    _escribir_wav(ruta_guia, guia)
    _escribir_mp3(ruta_mezcla, _retrasar(guia, 40), tmp_path)
    informe = calibrar_cancion(ruta_guia, ruta_mezcla)
    assert informe.desfase.ms == pytest.approx(40, abs=15), (
        f"el MP3 de la guía corrida +40 ms se midió {informe.desfase.ms:.1f}")
    assert informe.estadisticas, "la tabla de umbrales sale siempre"
    assert "boca_adelanto_ms" in informe.texto()


# ── la Boca espejo (los casos de motor.test.mjs) ────────────────────────────

def test_boca_umbral_e_histeresis():
    # motor.test.mjs: «la boca abre al cruzar el umbral y cierra por debajo de umbral − histéresis».
    # Los niveles van en bytes (la envolvente real es de bytes): 13, 26, 20, 15, 23 son
    # 0.051, 0.102, 0.078, 0.059 y 0.090 — los mismos papeles que 0.05, 0.1, 0.08, 0.069 y 0.09 del JS.
    niveles = bytes([13, 26, 20, 15, 23])
    assert simular_boca(niveles, 0.1, 0.03, 0, paso_ms=10) == [False, True, True, False, False]


def test_boca_suavizado_no_parpadea():
    # motor.test.mjs: «la boca no parpadea: no cambia más seguido que el suavizado». El JS llama a
    # actualizar en (0.2, 0), (0.0, 20), (0.2, 40), (0.0, 59), (0.0, 61), (0.2, 100), (0.2, 130);
    # aquí el nivel se mantiene entre llamadas (rejilla de 1 ms), como la página en cada cuadro.
    muestras = [(51, 0), (0, 20), (51, 40), (0, 59), (0, 61), (51, 100), (51, 130)]  # 51/255 = 0.2
    niveles = bytearray(131)
    ultimo = 0
    marcas = {ms: n for n, ms in muestras}
    for i in range(len(niveles)):
        if i in marcas:
            ultimo = marcas[i]
        niveles[i] = ultimo
    salida = simular_boca(bytes(niveles), 0.1, 0.02, 60, paso_ms=1)
    assert [salida[ms] for _, ms in muestras] == [True, True, True, True, False, False, True]


# ── las estadísticas de umbrales ─────────────────────────────────────────────

def _envolvente(porciones: list[tuple[int, int]]) -> bytes:
    """Una envolvente por tramos: (nivel 0–255, pasos de 20 ms)."""
    salida = bytearray()
    for nivel, pasos in porciones:
        salida += bytes([nivel]) * pasos
    return bytes(salida)


def test_estadisticas_ataques_y_suave_perdida():
    # silencio 1 s, voz fuerte 0.5 s, silencio 1 s, frase SUAVE (0.078) 0.4 s, silencio 1 s
    niveles = _envolvente([(0, 50), (200, 25), (0, 50), (20, 20), (0, 50)])
    hoy = estadisticas(niveles, 0.12, 0.04)
    assert hoy.ataques == 2
    assert hoy.ataques_perdidos_pct == 50.0, "la frase suave no llega al 0.12: ese ataque se pierde"
    assert hoy.cobertura_fuerte_pct == 100.0
    assert hoy.ataque_mediana_ms == 0, "la voz fuerte abre en el mismo paso en que cruza el piso"
    bajo = estadisticas(niveles, 0.06, 0.02)
    assert bajo.ataques_perdidos_pct == 0.0, "con el umbral en 0.06 la frase suave sí abre"
    assert bajo.suave_perdida_pct == 0.0
    assert hoy.suave_perdida_pct > 0, "y con el de hoy esa frase cuenta como voz suave perdida"


def test_estadisticas_sin_voz():
    e = estadisticas(bytes(500), 0.12, 0.04)
    assert e.ataques == 0 and e.ataque_mediana_ms is None and e.pct_abierta == 0.0


# ── la CLI ───────────────────────────────────────────────────────────────────

@pytest.mark.skipif(not HAY_FFMPEG, reason="sin ffmpeg no hay MP3 que medir")
def test_cli_boca_calibrar(tmp_path, capsys):
    from vtshow.cli import main
    guia = _voz_sintetica()
    ruta_guia = tmp_path / "guia.wav"
    ruta_mezcla = tmp_path / "mezcla.mp3"
    _escribir_wav(ruta_guia, guia)
    _escribir_mp3(ruta_mezcla, _retrasar(guia, 40), tmp_path)
    assert main(["boca", "calibrar", "--guia", str(ruta_guia), "--mezcla", str(ruta_mezcla)]) == 0
    salida = capsys.readouterr().out
    assert "desfase medido" in salida and "boca_adelanto_ms" in salida
