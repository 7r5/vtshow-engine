"""Cuánto suena un audio, para comparar una voz con otra lo mismo con lo mismo.

El RMS de todo el archivo engaña: depende de cuántas pausas tenga la frase (una palabra sola sale mucho
más «fuerte» que una frase con respiros, con la misma voz). Por eso se mide también el **RMS de la voz**:
solo las ventanas de 20 ms donde de verdad se habla (hasta 30 dB por debajo de la más fuerte y por encima
de -55 dBFS). Esa es la cifra que se compara entre dos audios.
"""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .audio import FRECUENCIA, Audio, AudioInvalido
from .filtros import LIMITE

VENTANA_MS = 20
RANGO_DB = 30
PISO_DBFS = -55.0
SUELO_DB = -120.0      # lo que vale el silencio total


@dataclass(frozen=True)
class Medida:
    duracion_ms: int
    pico_dbfs: float
    rms_dbfs: float          # de todo el audio, pausas incluidas
    voz_dbfs: float          # solo de las ventanas con voz: la que se compara
    voz_pct: float           # qué parte del audio es voz
    recortadas_pct: float    # muestras pegadas al tope (±31000), el recorte de la voz sonidera

    def texto(self) -> str:
        return (f"{self.duracion_ms / 1000:.2f} s · pico {self.pico_dbfs:.1f} dBFS · RMS total {self.rms_dbfs:.1f} dBFS · "
                f"RMS de la voz {self.voz_dbfs:.1f} dBFS ({self.voz_pct:.0f} % es voz) · recortadas {self.recortadas_pct:.2f} %")


def _db(valor: float) -> float:
    return max(SUELO_DB, 20 * float(np.log10(valor))) if valor > 0 else SUELO_DB


def _ventanas_con_voz(db_por_ventana: np.ndarray) -> np.ndarray:
    return (db_por_ventana >= db_por_ventana.max() - RANGO_DB) & (db_por_ventana >= PISO_DBFS)


def medir(audio: Audio) -> Medida:
    x = audio.a_float().astype(np.float64)
    if len(x) == 0 or not np.any(x):
        return Medida(audio.duracion_ms, SUELO_DB, SUELO_DB, SUELO_DB, 0.0, 0.0)
    n = max(1, int(audio.frecuencia * VENTANA_MS / 1000))
    k = max(1, len(x) // n)
    rms_ventana = np.sqrt((x[:k * n].reshape(k, n) ** 2).mean(axis=1))
    db_ventana = np.array([_db(v) for v in rms_ventana])
    con_voz = _ventanas_con_voz(db_ventana)
    voz = float(np.sqrt((rms_ventana[con_voz] ** 2).mean())) if con_voz.any() else 0.0
    return Medida(
        duracion_ms=audio.duracion_ms,
        pico_dbfs=_db(float(np.abs(x).max())),
        rms_dbfs=_db(float(np.sqrt((x ** 2).mean()))),
        voz_dbfs=_db(voz),
        voz_pct=100.0 * float(con_voz.mean()),
        recortadas_pct=100.0 * float((np.abs(audio.muestras.astype(np.int32)) >= round(LIMITE * 32768)).mean()),
    )


def leer(ruta: Path | str) -> Audio:
    """Un WAV mono de 16 bits tal cual; cualquier otro formato (mp3…) pasa por ffmpeg a mono de 22.05 kHz."""
    ruta = Path(ruta)
    datos = ruta.read_bytes()
    if ruta.suffix.lower() == ".wav":
        try:
            return Audio.desde_wav(datos)
        except AudioInvalido:
            pass            # un WAV estéreo o de otro formato también lo arregla ffmpeg
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise AudioInvalido(f"{ruta.name} no es un WAV mono de 16 bits y no hay ffmpeg para convertirlo")
    r = subprocess.run([ffmpeg, "-v", "error", "-i", str(ruta), "-ac", "1", "-ar", str(FRECUENCIA),
                        "-c:a", "pcm_s16le", "-f", "wav", "-"], capture_output=True, timeout=120)
    if r.returncode != 0:
        raise AudioInvalido(f"ffmpeg no pudo leer {ruta.name}: {r.stderr.decode(errors='replace')[:120]}")
    return Audio.desde_wav(r.stdout)
