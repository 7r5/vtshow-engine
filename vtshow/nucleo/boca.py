"""La envolvente de la boca: cuánto abre la voz en cada instante, sobre el reloj de la MEZCLA.

Antes la boca seguía la voz guía tocada APARTE de la mezcla: dos reproducciones que arrancan con latencias
distintas, y el desfase (el «−0.63 s») se arreglaba a oído con un número fijo. Ahora la cocina mide la voz una
sola vez, al cocinar, y entrega una lista de niveles por cada `paso_ms` de la canción. La escena la lee con el
cursor de la mezcla (un solo reloj): no hay segunda reproducción que se desfase.

Formato: `{"paso_ms": 20, "niveles": "<base64 de un byte por paso>"}`, 0 = boca cerrada, 255 = la voz más
fuerte de la canción (su percentil 98). Un byte por paso: 3 minutos son 9 000 bytes.
"""
from __future__ import annotations

import base64
import binascii

PASO_MS = 20
PASO_MIN_MS, PASO_MAX_MS = 10, 100
TOLERANCIA_MS = 2000      # cuánto puede diferir lo que dura la envolvente de lo que dura la mezcla
MAX_NIVELES = 75_000      # 25 min a 20 ms: cabe en lo que acepta la API


class BocaInvalida(ValueError):
    """La envolvente no sirve (formato, tamaño o no cuadra con la canción)."""


def codificar(niveles: bytes, paso_ms: int = PASO_MS) -> dict:
    return {"paso_ms": paso_ms, "niveles": base64.b64encode(bytes(niveles)).decode("ascii")}


def decodificar(boca: dict) -> bytes:
    """Los niveles, o BocaInvalida."""
    if not isinstance(boca, dict):
        raise BocaInvalida("la envolvente no es un objeto")
    paso = boca.get("paso_ms")
    if isinstance(paso, bool) or not isinstance(paso, int) or not PASO_MIN_MS <= paso <= PASO_MAX_MS:
        raise BocaInvalida(f"paso_ms fuera de {PASO_MIN_MS}–{PASO_MAX_MS}: {paso!r}")
    crudo = boca.get("niveles")
    if not isinstance(crudo, str) or not crudo:
        raise BocaInvalida("la envolvente no trae niveles")
    try:
        niveles = base64.b64decode(crudo, validate=True)
    except (binascii.Error, ValueError) as e:
        raise BocaInvalida(f"los niveles no son base64: {e}") from e
    if not 0 < len(niveles) <= MAX_NIVELES:
        raise BocaInvalida(f"la envolvente trae {len(niveles)} niveles")
    return niveles


def validar(boca: dict, duracion_ms: int) -> bytes:
    """Decodifica y comprueba que la envolvente dure lo mismo que la mezcla (dentro de la tolerancia)."""
    niveles = decodificar(boca)
    dura = len(niveles) * boca["paso_ms"]
    if abs(dura - duracion_ms) > TOLERANCIA_MS:
        raise BocaInvalida(f"la envolvente dura {dura} ms y la mezcla {duracion_ms} ms")
    return niveles


def nivel_en(boca: dict, cursor_ms: int, adelanto_ms: int = 0) -> int:
    """El nivel de la boca (0–255) que toca con el cursor de la mezcla. `adelanto_ms` > 0 adelanta la boca."""
    niveles = decodificar(boca)
    i = (int(cursor_ms) + int(adelanto_ms)) // boca["paso_ms"]
    return niveles[i] if 0 <= i < len(niveles) else 0
