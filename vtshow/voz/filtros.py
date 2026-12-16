"""Filtros de voz: cómo suena una línea con filtro (sonidera, aguda, robótica).

Se aplican sobre la voz limpia, nunca sobre lo que se guardó en la caché de
proveedor: cambiar un parámetro cuesta cero créditos. Los números vienen de
`biblia/emociones.yaml` (`filtros_de_voz.<emoción>.parametros`) y se aplican tal
cual; un parámetro que no existe es un error, no algo que se ignora, porque un
«tonos» mal escrito dejaría sonando la voz sin su filtro aprobado.

`grave_eco` sigue el reproductor que hoy transmite (la voz de sonidero aprobada):

1. **tono**: se remuestrea a ese factor (0.40 = al 40 % de la frecuencia, «grave al 60 %») y se
   devuelve a la duración original por traslape de ventanas triangulares: tono grave **a velocidad
   normal**, sin cámara lenta. (El reproductor de siempre traslapaba sin alinear la onda; aquí se alinea
   para que el tono no se deshaga. Mismo objetivo, mismo parámetro.)
2. **eco**: una repetición por cada ganancia (0.08 y 0.03), con su retardo. La cola del eco se
   queda: el audio dura lo que la frase más el último retardo.
3. **ganancia**: se multiplica y se recorta a ±31000 (de 32768), como el reproductor de siempre.

El orden importa (la ganancia va después del tono y del eco), y una prueba lo rompe a propósito.
"""
from __future__ import annotations

import numpy as np

from ..errores import Rechazado
from .audio import Audio

FX_VERSION = 1           # súbela cuando cambie el sonido de un filtro: invalida los audios con filtro guardados
LIMITE = 31_000 / 32_768
VENTANA_MS = 60          # ventana de traslape para devolver el tono grave a su duración
BUSQUEDA_MS = 15         # cuánto se puede mover una ventana para alinear su onda con la anterior
RETARDOS_ECO_MS = (250, 500, 750, 1000)


# ── piezas ────────────────────────────────────────────────────────

def remuestrear(x: np.ndarray, factor: float) -> np.ndarray:
    """Lee `x` a `factor` veces su velocidad: con 0.4 dura 2.5 veces más y suena al 40 % de su frecuencia."""
    if len(x) < 2:
        return x.copy()
    posiciones = np.arange(0, len(x) - 1, factor)
    return np.interp(posiciones, np.arange(len(x)), x).astype(np.float32)


def devolver_a_duracion(x: np.ndarray, largo: int, frecuencia: int) -> np.ndarray:
    """Acorta `x` a `largo` muestras sin cambiar su tono: traslape de ventanas con alineación de onda (WSOLA).

    Cada ventana se toma cerca de donde le toca, pero en el punto donde su onda sigue a la anterior
    (el de mayor correlación): sin eso, las ventanas se restan entre sí y el tono grave se deshace.
    """
    ventana = max(8, int(frecuencia * VENTANA_MS / 1000) // 4 * 4)
    salto = ventana // 2
    if len(x) < 2 * ventana or largo < 2 * ventana:
        return np.interp(np.linspace(0, max(len(x) - 1, 0), largo), np.arange(len(x)), x).astype(np.float32) \
            if len(x) > 1 else np.zeros(largo, np.float32)
    razon = len(x) / largo
    margen = int(frecuencia * BUSQUEDA_MS / 1000)
    relleno = np.concatenate([np.zeros(margen, np.float32), x, np.zeros(ventana + salto + 2 * margen + 2, np.float32)])
    hann = 0.5 - 0.5 * np.cos(2 * np.pi * np.arange(ventana) / ventana)
    cuadros = (largo - 1) // salto + 1
    suma = np.zeros(largo + ventana, np.float64)
    peso = np.zeros(largo + ventana, np.float64)
    elegido = 0
    for k in range(cuadros):
        nominal = int(round(k * salto * razon))
        if k:
            objetivo = relleno[margen + elegido + salto: margen + elegido + salto + ventana]
            cerca = relleno[margen + nominal - margen: margen + nominal + margen + ventana]
            elegido = nominal + int(np.argmax(np.correlate(cerca, objetivo, "valid"))) - margen
        else:
            elegido = nominal
        suma[k * salto:k * salto + ventana] += relleno[margen + elegido: margen + elegido + ventana] * hann
        peso[k * salto:k * salto + ventana] += hann
    return (suma[:largo] / np.maximum(peso[:largo], 1e-3)).astype(np.float32)


def grave(x: np.ndarray, tono: float, frecuencia: int) -> np.ndarray:
    """Baja el tono a `tono` (< 1) conservando la duración."""
    return devolver_a_duracion(remuestrear(x, tono), len(x), frecuencia)


def eco(x: np.ndarray, ganancias: list[float], retardos_ms: list[int], frecuencia: int) -> np.ndarray:
    muestras = [round(ms * frecuencia / 1000) for ms in retardos_ms]
    salida = np.zeros(len(x) + (max(muestras) if muestras else 0), np.float32)
    salida[:len(x)] = x
    for g, d in zip(ganancias, muestras):
        salida[d:d + len(x)] += g * x
    return salida


def amplificar(x: np.ndarray, ganancia: float) -> np.ndarray:
    return np.clip(x * ganancia, -LIMITE, LIMITE)


# ── los filtros ───────────────────────────────────────────────────

def _grave_eco(audio: Audio, p: dict) -> Audio:
    x = audio.a_float()
    if p["tono"] != 1.0:
        x = grave(x, p["tono"], audio.frecuencia)
    if p["eco"]:
        x = eco(x, p["eco"], p["eco_retardos_ms"], audio.frecuencia)
    return Audio.desde_float(amplificar(x, p["ganancia"]) if p["ganancia"] != 1.0 else x, audio.frecuencia)


def _aguda(audio: Audio, p: dict) -> Audio:
    """Más aguda y un poco más rápida, como la sorpresa del reproductor de siempre (remuestreo simple)."""
    x = remuestrear(audio.a_float(), p["tono"])
    return Audio.desde_float(amplificar(x, p["ganancia"]) if p["ganancia"] != 1.0 else x, audio.frecuencia)


def _robotico(audio: Audio, p: dict) -> Audio:
    x = audio.a_float()
    t = np.arange(len(x)) / audio.frecuencia
    y = (1 - p["mezcla"]) * x + p["mezcla"] * x * np.sin(2 * np.pi * p["modulacion_hz"] * t)
    return Audio.desde_float(amplificar(y, p["ganancia"]) if p["ganancia"] != 1.0 else y, audio.frecuencia)


def _numero(nombre: str, v, minimo: float, maximo: float) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not minimo <= v <= maximo:
        raise Rechazado("voz_filtro_invalido", f"«{nombre}» va entre {minimo} y {maximo}, llegó {v!r}")
    return float(v)


def _lista(nombre: str, v, minimo: float, maximo: float, largo: int = 4) -> list[float]:
    if not isinstance(v, (list, tuple)) or len(v) > largo:
        raise Rechazado("voz_filtro_invalido", f"«{nombre}» es una lista de hasta {largo} números")
    return [_numero(nombre, x, minimo, maximo) for x in v]


def _parametros_grave_eco(p: dict) -> dict:
    ganancias = _lista("eco", p.get("eco", []), 0.0, 0.9)
    retardos = p.get("eco_retardos_ms")
    retardos = [int(x) for x in _lista("eco_retardos_ms", retardos, 20, 1500)] if retardos is not None \
        else list(RETARDOS_ECO_MS[:len(ganancias)])
    if len(retardos) != len(ganancias):
        raise Rechazado("voz_filtro_invalido", "«eco» y «eco_retardos_ms» tienen que ser del mismo largo")
    return {"tono": _numero("tono", p.get("tono", 1.0), 0.25, 1.0), "eco": ganancias,
            "eco_retardos_ms": retardos, "ganancia": _numero("ganancia", p.get("ganancia", 1.0), 0.1, 4.0)}


def _parametros_aguda(p: dict) -> dict:
    return {"tono": _numero("tono", p.get("tono", 1.16), 1.0, 2.0),
            "ganancia": _numero("ganancia", p.get("ganancia", 1.0), 0.1, 4.0)}


def _parametros_robotico(p: dict) -> dict:
    return {"modulacion_hz": _numero("modulacion_hz", p.get("modulacion_hz", 50), 10, 400),
            "mezcla": _numero("mezcla", p.get("mezcla", 0.6), 0.0, 1.0),
            "ganancia": _numero("ganancia", p.get("ganancia", 1.0), 0.1, 4.0)}


FILTROS = {
    "grave_eco": (_parametros_grave_eco, _grave_eco, {"tono", "eco", "eco_retardos_ms", "ganancia"}),
    "aguda": (_parametros_aguda, _aguda, {"tono", "ganancia"}),
    "robotico": (_parametros_robotico, _robotico, {"modulacion_hz", "mezcla", "ganancia"}),
}


def revisar(filtro: str, parametros: dict | None = None) -> dict:
    """Los parámetros completos (con sus valores por defecto) o `Rechazado`. Lo mismo que se guarda en la caché."""
    if filtro not in FILTROS:
        raise Rechazado("voz_filtro_invalido", f"no hay un filtro de voz «{filtro}»; los hay: {', '.join(sorted(FILTROS))}")
    parametros = parametros or {}
    validar, _, conocidos = FILTROS[filtro]
    sobran = sorted(set(parametros) - conocidos)
    if sobran:
        raise Rechazado("voz_filtro_invalido", f"«{filtro}» no tiene los parámetros {sobran}; los suyos: {sorted(conocidos)}")
    return validar(parametros)


def aplicar(audio: Audio, filtro: str, parametros: dict | None = None) -> Audio:
    completos = revisar(filtro, parametros)
    return FILTROS[filtro][1](audio, completos)
