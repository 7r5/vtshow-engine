"""La letra cronometrada de la cocina (Whisper, en segundos) como la pide el Núcleo.

La cocina deja `{"idioma": "es", "lineas": [{"inicio": 12.34, "fin": 15.0, "texto": "…"}]}`
con tiempos en SEGUNDOS. La API pide milisegundos, en orden y dentro de la canción
(la base rechaza lo contrario). Nada se arregla en silencio: cada ajuste deja un
aviso que llega al manager.
"""
from __future__ import annotations

import math

MAX_LINEAS = 400
MAX_TEXTO = 200
MIN_LINEA_MS = 500          # una línea que Whisper dejó sin duración se muestra al menos esto


def _segundos(valor) -> float | None:
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return None
    return float(valor) if math.isfinite(valor) and valor >= 0 else None


def a_milisegundos(crudo, duracion_ms: int) -> tuple[list[dict], list[str]]:
    """(líneas listas para la API, avisos). Sin letra utilizable regresa ([], [por qué])."""
    lineas = crudo.get("lineas") if isinstance(crudo, dict) else crudo
    if not isinstance(lineas, list):
        return [], ["la letra no tiene el formato esperado: no habrá karaoke"]
    avisos: list[str] = []
    buenas: list[dict] = []
    descartadas = recortadas = 0
    for linea in lineas:
        if not isinstance(linea, dict) or not isinstance(linea.get("texto"), str):
            descartadas += 1
            continue
        texto = " ".join(linea["texto"].split())
        inicio_s, fin_s = _segundos(linea.get("inicio")), _segundos(linea.get("fin"))
        if not texto or inicio_s is None or fin_s is None:
            descartadas += 1
            continue
        if len(texto) > MAX_TEXTO:
            texto = texto[:MAX_TEXTO].rsplit(" ", 1)[0].rstrip(" ,;:") or texto[:MAX_TEXTO]
            recortadas += 1
        inicio, fin = round(inicio_s * 1000), round(fin_s * 1000)
        if inicio >= duracion_ms:
            descartadas += 1            # después del final de la canción: ruido de Whisper
            continue
        fin = min(max(fin, inicio + MIN_LINEA_MS), duracion_ms)
        if fin <= inicio:
            descartadas += 1
            continue
        buenas.append({"inicio_ms": inicio, "fin_ms": fin, "texto": texto})
    buenas.sort(key=lambda x: x["inicio_ms"])     # estable: dos líneas con el mismo inicio quedan como llegaron
    if descartadas:
        avisos.append(f"letra: {descartadas} línea(s) inservibles descartadas")
    if recortadas:
        avisos.append(f"letra: {recortadas} línea(s) de más de {MAX_TEXTO} caracteres recortadas")
    if len(buenas) > MAX_LINEAS:
        return [], avisos + [f"letra: {len(buenas)} líneas (máximo {MAX_LINEAS}): no habrá karaoke"]
    if not buenas:
        return [], avisos + ["la canción no trae letra transcrita: no habrá karaoke"]
    return buenas, avisos
