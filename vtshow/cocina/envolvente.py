"""Mide la voz guía UNA vez, al cocinar, y la vuelve la envolvente de la boca (ver vtshow/nucleo/boca.py).

La voz guía es la voz convertida y nivelada de la cocina. La mezcla se arma con `amix` poniendo las dos pistas a
partir del segundo 0, así que la línea de tiempo de la guía ES la de la mezcla: medirla aquí deja la boca sobre
el mismo reloj que el audio que sale al aire, sin tocar una segunda reproducción.

Solo WAV PCM de 16 bits (lo que escribe la cocina). Cualquier otra cosa levanta `EnvolventeIlegible` y el
adaptador avisa; la canción se entrega igual con la guía, como antes.
"""
from __future__ import annotations

import array
import math
import sys
import wave
from operator import mul
from pathlib import Path

from ..nucleo import boca

MAX_BYTES = 600 * 1024 * 1024
UMBRAL_RELATIVO = 0.05      # por debajo de esto (−26 dB bajo la voz fuerte) la boca está cerrada: es ruido o eco
PERCENTIL_REFERENCIA = 0.98
PISO_ABSOLUTO = 0.003       # −50 dBFS: una guía más baja que esto es silencio con ruido; normalizarla abriría la boca siempre


class EnvolventeIlegible(Exception):
    """No se pudo sacar la envolvente (formato, silencio, o no es la guía de esta mezcla)."""


def desde_wav(ruta: Path, duracion_mezcla_ms: int) -> dict:
    """{"paso_ms", "niveles"} de la guía en `ruta`, o EnvolventeIlegible."""
    try:
        if ruta.stat().st_size > MAX_BYTES:
            raise EnvolventeIlegible("el archivo de la guía es enorme")
        with wave.open(str(ruta), "rb") as w:
            canales, ancho, tasa, cuadros = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
            if ancho != 2:
                raise EnvolventeIlegible(f"la guía no es PCM de 16 bits (es de {ancho * 8})")
            if not 4000 <= tasa <= 192_000 or canales < 1:
                raise EnvolventeIlegible(f"formato raro: {canales} canales a {tasa} Hz")
            dura_ms = round(cuadros * 1000 / tasa)
            if abs(dura_ms - duracion_mezcla_ms) > boca.TOLERANCIA_MS:
                raise EnvolventeIlegible(f"la guía dura {dura_ms} ms y la mezcla {duracion_mezcla_ms} ms: "
                                         "no parece ser su voz")
            rms = _rms_por_paso(w, tasa, cuadros)
    except (wave.Error, EOFError, OSError) as e:
        raise EnvolventeIlegible(f"no pude leer la guía como WAV: {e}") from e
    activos = sorted(r for r in rms if r > 0)
    if not activos:
        raise EnvolventeIlegible("la guía está en silencio")
    ref = activos[min(len(activos) - 1, int(len(activos) * PERCENTIL_REFERENCIA))]
    if ref < PISO_ABSOLUTO:
        raise EnvolventeIlegible("la guía está en silencio (solo ruido)")
    niveles = bytes(0 if r < ref * UMBRAL_RELATIVO else min(255, round(255 * r / ref)) for r in rms)
    if not any(niveles):
        raise EnvolventeIlegible("la guía no tiene voz que mover la boca")
    return boca.codificar(niveles)


def _rms_por_paso(w: wave.Wave_read, tasa: int, cuadros: int) -> list[float]:
    """RMS (0–1) de cada `PASO_MS`. Los límites se redondean desde el inicio, así que no se acumula deriva
    aunque la tasa no divida el paso."""
    paso_s = boca.PASO_MS / 1000
    pasos = math.ceil(cuadros / (tasa * paso_s))
    salida, leidos = [], 0
    for i in range(1, pasos + 1):
        hasta = min(cuadros, round(i * tasa * paso_s))
        n = hasta - leidos
        leidos = hasta
        datos = array.array("h")
        datos.frombytes(w.readframes(n))
        if sys.byteorder == "big":
            datos.byteswap()
        salida.append(math.sqrt(sum(map(mul, datos, datos)) / len(datos)) / 32768 if len(datos) else 0.0)
    return salida
