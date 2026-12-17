"""Cuánto se adelanta o se atrasa el audio respecto al video, medido en el stream que sale del pod.

La página de escena (y cualquier escena que quiera medirse) hace dos cosas a la vez cada `pulso_s` segundos: un
destello blanco de 64×64 en la esquina superior izquierda y un pitido de 1 kHz. Aquí se lee el stream, tal como
lo vería un espectador, y se busca cuándo empieza cada destello en el video y cuándo cada pitido en el audio.

    desfase = (cuándo suena el pitido) − (cuándo aparece el destello)

Positivo: el audio llega tarde. Negativo: llega antes que la imagen. Es la mediana de todos los pares de la
ventana (unos 6 en 14 s). Lo que mide es todo el camino: página, Chromium, PulseAudio, FFmpeg, RTMP y MediaMTX.

La resolución es de unos ±20 ms: el video tiene un fotograma cada 33 ms y el audio se mira en ventanas de 10 ms.
Cada inicio se ubica a la mitad de su ventana (no al principio) para que no quede un sesgo. Sobra para decidir
contra un umbral de 100 ms; no sirve para afinar a 5 ms.
"""
from __future__ import annotations

import re
import statistics
import subprocess
import tempfile
from pathlib import Path

VENTANA_AUDIO_MS = 10
LADO_MARCADOR = 64                  # el cuadro del destello, arriba a la izquierda
MIN_PARES = 3
SALTO_VIDEO_MINIMO = 100            # de luma (0–255) entre apagado y encendido: menos que eso no es un destello
SALTO_AUDIO_MINIMO_DB = 8.0         # el pitido tiene que superar al colchón por lo menos esto

_FRAME = re.compile(r"pts_time:(\S+)")
_VALOR = re.compile(r"=(-?\w[\w.+-]*)$")


def _leer_metadatos(texto: str, clave: str) -> list[tuple[float, float]]:
    """Pares (tiempo, valor) del archivo que escribe el filtro `metadata=print`."""
    salida: list[tuple[float, float]] = []
    t: float | None = None
    for linea in texto.splitlines():
        m = _FRAME.search(linea)
        if m:
            t = float(m.group(1))
        elif t is not None and clave in linea:
            valor = linea.split("=", 1)[1].strip()
            salida.append((t, float("-inf") if valor in ("-inf", "-Inf") else float(valor)))
            t = None
    return salida


def inicios_de_video(muestras: list[tuple[float, float]]) -> list[float]:
    """Instantes en que el marcador pasa de apagado a encendido (a la mitad del fotograma que lo muestra)."""
    if len(muestras) < 3:
        return []
    valores = [v for _, v in muestras]
    bajo, alto = min(valores), max(valores)
    if alto - bajo < SALTO_VIDEO_MINIMO:
        return []
    umbral = (alto + bajo) / 2
    intervalo = statistics.median(b[0] - a[0] for a, b in zip(muestras, muestras[1:]))
    return [t - intervalo / 2 for (_, v0), (t, v1) in zip(muestras, muestras[1:]) if v0 < umbral <= v1]


PISO_DB = -120.0                    # el silencio digital (-inf) cuenta como esto


def inicios_de_audio(muestras: list[tuple[float, float]]) -> list[float]:
    """Instantes en que el pitido sube sobre el fondo (a la mitad de la ventana de 10 ms). El fondo puede ser silencio."""
    if len(muestras) < 10:
        return []
    muestras = [(t, max(v, PISO_DB)) for t, v in muestras]
    valores = [v for _, v in muestras]
    mediana, alto = statistics.median(valores), max(valores)
    if alto - mediana < SALTO_AUDIO_MINIMO_DB:
        return []
    umbral = mediana + (alto - mediana) / 2
    return [t + VENTANA_AUDIO_MS / 2000 for (_, v0), (t, v1) in zip(muestras, muestras[1:]) if v0 < umbral <= v1]


def emparejar(video: list[float], audio: list[float], pulso_s: float) -> list[float]:
    """Desfase en ms de cada destello con el pitido más cercano (a menos de medio pulso)."""
    pares = []
    for v in video:
        a = min(audio, key=lambda x: abs(x - v), default=None)
        if a is not None and abs(a - v) < pulso_s / 2:
            pares.append((a - v) * 1000)
    return pares


def analizar(texto_video: str, texto_audio: str, pulso_s: float = 2.0) -> dict:
    video = inicios_de_video(_leer_metadatos(texto_video, "lavfi.signalstats.YAVG"))
    audio = inicios_de_audio(_leer_metadatos(texto_audio, "lavfi.astats.Overall.RMS_level"))
    pares = emparejar(video, audio, pulso_s)
    base = {"destellos": len(video), "pitidos": len(audio), "pares": len(pares)}
    if len(pares) < MIN_PARES:
        motivo = ("no se vio ningún destello en el video" if not video else
                  "no se oyó ningún pitido en el audio" if not audio else "no hay suficientes pares destello-pitido")
        return {**base, "desfase_ms": None, "motivo": motivo}
    return {**base, "desfase_ms": round(statistics.median(pares), 1), "min_ms": round(min(pares), 1),
            "max_ms": round(max(pares), 1), "dispersion_ms": round(max(pares) - min(pares), 1), "motivo": ""}


def medir(entrada: str, *, segundos: float = 14.0, pulso_s: float = 2.0, ffmpeg: str = "ffmpeg") -> dict:
    """Lee `entrada` (la URL del stream, o un archivo) durante `segundos` y calcula el desfase."""
    with tempfile.TemporaryDirectory(prefix="desfase-") as tmp:
        v, a = Path(tmp) / "video.txt", Path(tmp) / "audio.txt"
        # Los dos filtros escriben aparte; los archivos van con ruta relativa al directorio de trabajo, para no
        # tener que escapar caracteres raros de rutas dentro de la expresión del filtro.
        marcador = LADO_MARCADOR
        argv = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-t", f"{segundos:g}", "-i", entrada,
                "-map", "0:v:0", "-vf", f"crop={marcador}:{marcador}:0:0,signalstats,metadata=print:key=lavfi.signalstats.YAVG:file=video.txt",
                "-f", "null", "-",
                "-map", "0:a:0", "-af", f"asetnsamples=n={48 * VENTANA_AUDIO_MS}:p=0,astats=metadata=1:reset=1,"
                                        "ametadata=print:key=lavfi.astats.Overall.RMS_level:file=audio.txt",
                "-f", "null", "-"]
        try:
            r = subprocess.run(argv, cwd=tmp, capture_output=True, timeout=segundos + 30)
        except subprocess.TimeoutExpired:
            return {"desfase_ms": None, "motivo": f"FFmpeg no terminó de leer en {segundos + 30:g} s", "pares": 0}
        if r.returncode != 0 or not v.exists() or not a.exists():
            return {"desfase_ms": None, "pares": 0, "motivo": "no se pudo leer el stream: " +
                    r.stderr.decode("utf-8", "replace").strip()[-300:]}
        return analizar(v.read_text(), a.read_text(), pulso_s)
