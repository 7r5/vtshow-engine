"""Lo que la cocina falsa y las pruebas saben las dos: dónde suena la voz de la guía falsa."""
from __future__ import annotations

import array
import math
import random
import wave
from pathlib import Path

DURACION_S = 180.0
TASA = 8000
RAFAGAS_S = [(2.0, 3.5), (10.0, 10.6), (60.0, 62.0)]     # (desde, hasta) en segundos de la MEZCLA: ahí canta la voz
RAFAGAS_CANTADAS_S = [(20.0 + 5 * k, 23.5 + 5 * k) for k in range(30)]    # una línea de 3.5 s cada 5 s, de 0:20 a 2:48


def escribir_guia(ruta: Path, *, duracion_s: float = DURACION_S, rafagas=RAFAGAS_S, silencio: bool = False,
                  ruido: float = 0.0, tasa: int = TASA, canales: int = 1, retardo_s: float = 0.0) -> None:
    """Un WAV de 16 bits con tonos en `rafagas` (+ `retardo_s`) y silencio (o un poco de `ruido`) en el resto."""
    azar = random.Random(7)
    n = round(duracion_s * tasa)
    datos = array.array("h", [0]) * n
    if ruido:
        for i in range(0, n, 5):
            datos[i] = round(azar.uniform(-1, 1) * ruido * 32767)
    if not silencio:
        for desde, hasta in rafagas:
            for i in range(round((desde + retardo_s) * tasa), min(n, round((hasta + retardo_s) * tasa))):
                datos[i] = round(12000 * math.sin(2 * math.pi * 220 * i / tasa))
    if canales > 1:
        mono = datos
        datos = array.array("h")
        for x in mono:
            datos.extend([x] * canales)
    with wave.open(str(ruta), "wb") as w:
        w.setnchannels(canales)
        w.setsampwidth(2)
        w.setframerate(tasa)
        w.writeframes(datos.tobytes())
