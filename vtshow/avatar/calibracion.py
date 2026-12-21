"""Calibración de la boca: la parte que se MIDE de `boca_adelanto_ms` y de los umbrales (issue #20).

El ajuste fino de la boca tiene dos partes. Una se decide escuchando, con el modelo real y el manager
delante — eso no lo sustituye ningún número. La otra se mide con los archivos que ya existen, y es la
que este módulo hace, para que la sesión de escucha llegue con los candidatos ya reducidos:

- **El desfase de la mezcla.** La envolvente se mide sobre la guía WAV, pero lo que suena es la mezcla
  en MP3, y el códec mete su retardo: al decodificarla, la voz suena unos milisegundos DESPUÉS de donde
  la línea de tiempo de la guía la pone. Como la escena lee la envolvente con el cursor de la mezcla
  (`cursor + boca_adelanto_ms`), ese retardo se compensa adelantando la lectura: el `boca_adelanto_ms`
  que sugiere la medición es el desfase cambiado de signo. Se mide correlacionando los ataques
  (subidas) de la envolvente de la guía con los de la mezcla decodificada, con la envolvente cruda
  como contraste. Lo que NO se mide aquí es el retardo de la salida del pod (navegador, HDMI, tele):
  ese solo se caza escuchando, y es la diferencia entre el sugerido y el valor final.

- **Los umbrales sobre envolventes reales.** Con la envolvente que la cocina ya midió de canciones de
  verdad se simula la boca del motor (la misma `Boca` de `web/motor.js`, con su histéresis y su
  suavizado) para cada candidato de `umbral_envolvente`/`histeresis_envolvente` y se reporta cuánto
  abre, cuánta voz fuerte cubre, cuánto tardan los ataques en abrir, cuántos ataques se pierden y
  cuánta voz suave sostenida se queda sin abrir. Eso no elige el umbral: deja la decisión del manager
  entre dos o tres candidatos con números, en vez de entre todos los posibles a ciegas.

Se usa desde la CLI: `vtshow boca calibrar --guia <voz.wav> --mezcla <cancion.mp3>`.
"""
from __future__ import annotations

import io
import shutil
import subprocess
import wave
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from ..cocina.envolvente import desde_wav as envolvente_desde_wav
from ..nucleo import boca as _boca

FRECUENCIA = 44_100          # la de la guía y la de la mezcla (mp3_44100_128)
PASO_FINO_MS = 5             # la rejilla de la correlación: más fina que el paso de la envolvente (20 ms)
MAX_DESFASE_MS = 400         # ventana de búsqueda del desfase; el códec anda por decenas de ms
PISO_VOZ = 0.05              # el mismo piso relativo de la cocina: por debajo, la envolvente ya viene en 0
NIVEL_FUERTE = 0.30          # voz clara: a este nivel la boca tiene que estar abierta sí o sí
SILENCIO_ATAQUE_MS = 300     # un ataque es voz que arranca tras al menos este silencio
FIN_VOZ_MS = 100             # la voz de un ataque se da por terminada tras este rato bajo el piso
SUAVE_MIN_MS = 200           # un tramo suave sostenido: lo que dura como mínimo una frase cantada suave

# Los candidatos que se comparan: el de hoy primero. El 0.06 está porque sobre las envolventes reales
# fue el que menos ataques perdió sin abrir de más (medición del 2026-12-20, ver docs/decisiones.md).
CANDIDATOS: tuple[tuple[float, float], ...] = ((0.12, 0.04), (0.10, 0.03), (0.08, 0.03),
                                               (0.06, 0.02), (0.15, 0.05))


class CalibracionInvalida(ValueError):
    """No se pudo medir: falta ffmpeg, un archivo no se lee o no trae voz que correlacionar."""


# ── audio ────────────────────────────────────────────────────────────────────

def _pcm_mono(ruta: Path, frecuencia: int = FRECUENCIA) -> np.ndarray:
    """El audio de `ruta` (WAV, MP3, lo que lea ffmpeg) como float mono a `frecuencia` Hz."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise CalibracionInvalida("falta ffmpeg: sin él no se puede decodificar la mezcla")
    try:
        r = subprocess.run([ffmpeg, "-v", "error", "-i", str(ruta), "-ac", "1", "-ar", str(frecuencia),
                            "-c:a", "pcm_s16le", "-f", "wav", "pipe:1"],
                           capture_output=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as e:
        raise CalibracionInvalida(f"ffmpeg no pudo con «{ruta.name}» ({type(e).__name__})") from e
    if r.returncode != 0 or not r.stdout:
        raise CalibracionInvalida(f"ffmpeg no decodificó «{ruta.name}»: "
                                  + r.stderr.decode(errors="replace")[:160])
    try:
        with wave.open(io.BytesIO(r.stdout), "rb") as w:
            crudo = w.readframes(w.getnframes())
    except (wave.Error, EOFError) as e:
        raise CalibracionInvalida(f"lo decodificado de «{ruta.name}» no es un WAV legible: {e}") from e
    return np.frombuffer(crudo, dtype="<i2").astype(np.float32) / 32768.0


def _rms_por_paso(x: np.ndarray, frecuencia: int, paso_ms: int) -> np.ndarray:
    paso = round(frecuencia * paso_ms / 1000)
    n = len(x) // paso
    if n == 0:
        return np.zeros(0)
    return np.sqrt((x[:n * paso].reshape(n, paso).astype(np.float64) ** 2).mean(axis=1))


def _ataques(env: np.ndarray) -> np.ndarray:
    """Cuánto sube la envolvente en cada paso (las bajadas no dicen dónde empieza la voz)."""
    return np.clip(np.diff(env, prepend=0.0), 0.0, None)


def _pico_correlacion(senal: np.ndarray, referencia: np.ndarray, max_pasos: int) -> tuple[float, float]:
    """El retardo (en pasos, con decimales) que mejor alinea `senal` sobre `referencia`, y su fuerza.

    Positivo = `senal` suena DESPUÉS de `referencia` ese tanto. La fuerza es el pico dividido entre la
    mediana de la correlación en la ventana: un pico claro vale varias veces la mediana.
    """
    n = 1 << int(np.ceil(np.log2(len(senal) + len(referencia) + 1)))
    f_s = np.fft.rfft(senal, n)
    f_r = np.fft.rfft(referencia, n)
    corr = np.fft.irfft(f_s * np.conj(f_r), n)   # corr[k] = Σ senal[t] · referencia[t−k] (circular)
    ventana = np.concatenate([corr[:max_pasos + 1], corr[-max_pasos:]])
    i = int(np.argmax(ventana))
    # Índices de la ventana: 0..max_pasos son retardos 0..max_pasos; el resto, retardos −max_pasos..−1.
    k = i if i <= max_pasos else i - (2 * max_pasos + 1)
    pico = float(ventana[i])
    base = float(np.median(np.abs(ventana))) or 1.0
    # Interpolación parabólica sobre el pico, con los vecinos circulares de la correlación completa.
    def en(retardo: int) -> float:
        return float(corr[retardo % n])
    y0, y1, y2 = en(k - 1), en(k), en(k + 1)
    denom = y0 - 2 * y1 + y2
    fraccion = 0.5 * (y0 - y2) / denom if denom else 0.0
    fraccion = float(np.clip(fraccion, -1.0, 1.0))
    return k + fraccion, pico / base


# ── el desfase ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Desfase:
    ms: float                # cuánto DESPUÉS suena la mezcla que la guía, por los ataques
    ms_envolvente: float     # el mismo cálculo sobre la envolvente cruda (contraste)
    fuerza: float            # qué tan claro es el pico de ataques (pico / mediana)

    @property
    def adelanto_sugerido_ms(self) -> int:
        """El `boca_adelanto_ms` que compensa lo medido: la boca lee la envolvente antes del cursor."""
        return -round(self.ms)


def medir_desfase(guia: np.ndarray, mezcla: np.ndarray, frecuencia: int = FRECUENCIA,
                  paso_ms: int = PASO_FINO_MS, max_ms: int = MAX_DESFASE_MS) -> Desfase:
    """El desfase entre la guía y la mezcla decodificada. Positivo = la mezcla suena tarde."""
    env_g = _rms_por_paso(guia, frecuencia, paso_ms)
    env_m = _rms_por_paso(mezcla, frecuencia, paso_ms)
    n = min(len(env_g), len(env_m))
    if n < 100:
        raise CalibracionInvalida("los audios son demasiado cortos para correlacionar")
    env_g, env_m = env_g[:n], env_m[:n]
    if not np.any(env_g) or not np.any(env_m):
        raise CalibracionInvalida("alguno de los dos audios está en silencio: no hay voz que correlacionar")
    max_pasos = round(max_ms / paso_ms)
    k_ataque, fuerza = _pico_correlacion(_ataques(env_m), _ataques(env_g), max_pasos)
    k_env, _ = _pico_correlacion(env_m, env_g, max_pasos)
    return Desfase(ms=k_ataque * paso_ms, ms_envolvente=k_env * paso_ms, fuerza=fuerza)


# ── la boca, simulada ────────────────────────────────────────────────────────

def simular_boca(niveles: bytes, umbral: float, histeresis: float, suavizado_ms: int,
                 paso_ms: int = 20) -> list[bool]:
    """La `Boca` de `web/motor.js`, paso a paso sobre la envolvente (cada paso en su instante).

    Espejo exacto del JS: abre al cruzar `umbral`, cierra por debajo de `umbral − histeresis`, y no
    cambia más seguido que `suavizado_ms`. En la página el `ms` es el reloj de los cuadros; aquí es el
    instante de cada paso de la envolvente, como en la simulación de `pruebas/avatar/simulacion.mjs`.
    """
    abierta = False
    ultimo_cambio = -np.inf
    ultimo_ms = -np.inf
    salida: list[bool] = []
    for i, byte in enumerate(niveles):
        ms = i * paso_ms
        if ms < ultimo_ms:                       # el tiempo retrocedió: otra canción (como en el JS)
            abierta, ultimo_cambio = False, -np.inf
        ultimo_ms = ms
        nivel = byte / 255
        quiere = nivel >= umbral - histeresis if abierta else nivel >= umbral
        if quiere != abierta and ms - ultimo_cambio >= suavizado_ms:
            abierta = quiere
            ultimo_cambio = ms
        salida.append(abierta)
    return salida


@dataclass
class _Conteos:
    pasos: int = 0
    abierta: int = 0
    fuerte: int = 0
    fuerte_abierta: int = 0
    con_voz: int = 0
    suave_perdida: int = 0
    aperturas: int = 0
    retardos: list[float] = field(default_factory=list)
    ataques: int = 0
    ataques_perdidos: int = 0

    def sumar(self, otro: "_Conteos") -> None:
        for campo in ("pasos", "abierta", "fuerte", "fuerte_abierta", "con_voz",
                      "suave_perdida", "aperturas", "ataques", "ataques_perdidos"):
            setattr(self, campo, getattr(self, campo) + getattr(otro, campo))
        self.retardos.extend(otro.retardos)


def _contar(niveles: bytes, umbral: float, histeresis: float, suavizado_ms: int, paso_ms: int) -> _Conteos:
    boca = simular_boca(niveles, umbral, histeresis, suavizado_ms, paso_ms)
    c = _Conteos(pasos=len(niveles))
    nivel = [b / 255 for b in niveles]
    c.abierta = sum(boca)
    for i, nv in enumerate(nivel):
        if nv >= NIVEL_FUERTE:
            c.fuerte += 1
            c.fuerte_abierta += 1 if boca[i] else 0
        if nv >= PISO_VOZ:
            c.con_voz += 1
    c.aperturas = sum(1 for i, a in enumerate(boca) if a and (i == 0 or not boca[i - 1]))
    # Ataques: la voz cruza el piso tras un silencio largo; el retardo es lo que la boca tarda en abrir
    # desde ahí, y el ataque se pierde si la voz se acaba (cae bajo el piso un rato) sin que abra.
    silencio_min = round(SILENCIO_ATAQUE_MS / paso_ms)
    fin_min = round(FIN_VOZ_MS / paso_ms)
    i = 0
    bajo = silencio_min          # la canción empieza «en silencio»: el primer arranque también cuenta
    while i < len(nivel):
        if nivel[i] < PISO_VOZ:
            bajo += 1
            i += 1
            continue
        if bajo < silencio_min:
            i += 1
            continue
        c.ataques += 1
        apertura = None
        j = i
        racha_fin = 0
        while j < len(nivel):
            if boca[j] and apertura is None:
                apertura = j
            if nivel[j] < PISO_VOZ:
                racha_fin += 1
                if racha_fin >= fin_min:
                    break
            else:
                racha_fin = 0
            j += 1
        if apertura is None:
            c.ataques_perdidos += 1
        else:
            c.retardos.append((apertura - i) * paso_ms)
        bajo = 0
        i = max(j, i + 1)
    # Voz suave sostenida que nunca llega al umbral: tramos con voz bajo el umbral de al menos
    # SUAVE_MIN_MS; sus pasos con la boca cerrada son voz cantada que el avatar no acompaña.
    suave_min = round(SUAVE_MIN_MS / paso_ms)
    i = 0
    while i < len(nivel):
        if PISO_VOZ <= nivel[i] < umbral:
            j = i
            while j < len(nivel) and PISO_VOZ <= nivel[j] < umbral:
                j += 1
            if j - i >= suave_min:
                c.suave_perdida += sum(1 for k in range(i, j) if not boca[k])
            i = j
        else:
            i += 1
    return c


@dataclass(frozen=True)
class Estadisticas:
    umbral: float
    histeresis: float
    canciones: int
    minutos: float
    pct_abierta: float                 # % del tiempo total con la boca abierta
    cobertura_fuerte_pct: float        # de la voz clara (≥ 0.30), % con la boca abierta
    ataques: int
    ataque_mediana_ms: float | None    # lo que tarda la boca en abrir tras un arranque de voz
    ataque_p90_ms: float | None
    ataques_perdidos_pct: float        # ataques cuya voz termina sin que la boca abra nunca
    suave_perdida_pct: float           # de los pasos con voz, % de suave sostenida con la boca cerrada
    aperturas_por_min: float

    def texto(self) -> str:
        med = "—" if self.ataque_mediana_ms is None else f"{self.ataque_mediana_ms:.0f}"
        p90 = "—" if self.ataque_p90_ms is None else f"{self.ataque_p90_ms:.0f}"
        return (f"umbral {self.umbral:.2f} / histéresis {self.histeresis:.2f}: "
                f"abierta {self.pct_abierta:.1f} % · voz fuerte cubierta {self.cobertura_fuerte_pct:.1f} % · "
                f"ataque mediana {med} ms, p90 {p90} ms · ataques perdidos {self.ataques_perdidos_pct:.1f} % · "
                f"voz suave perdida {self.suave_perdida_pct:.1f} % · {self.aperturas_por_min:.1f} aperturas/min")


def _resumir(c: _Conteos, umbral: float, histeresis: float, canciones: int, paso_ms: int) -> Estadisticas:
    def pct(parte: int, todo: int) -> float:
        return 100.0 * parte / todo if todo else 0.0
    retardos = sorted(c.retardos)
    def percentil(p: float) -> float | None:
        if not retardos:
            return None
        return float(retardos[min(len(retardos) - 1, int(len(retardos) * p))])
    minutos = c.pasos * paso_ms / 60_000
    return Estadisticas(
        umbral=umbral, histeresis=histeresis, canciones=canciones,
        minutos=minutos,
        pct_abierta=pct(c.abierta, c.pasos),
        cobertura_fuerte_pct=pct(c.fuerte_abierta, c.fuerte),
        ataques=c.ataques,
        ataque_mediana_ms=percentil(0.5),
        ataque_p90_ms=percentil(0.9),
        ataques_perdidos_pct=pct(c.ataques_perdidos, c.ataques),
        suave_perdida_pct=pct(c.suave_perdida, c.con_voz),
        aperturas_por_min=c.aperturas / minutos if minutos else 0.0,
    )


def estadisticas(niveles: bytes, umbral: float, histeresis: float, suavizado_ms: int = 60,
                 paso_ms: int = 20) -> Estadisticas:
    """Las estadísticas de la boca sobre UNA envolvente (una canción)."""
    return _resumir(_contar(niveles, umbral, histeresis, suavizado_ms, paso_ms),
                    umbral, histeresis, canciones=1, paso_ms=paso_ms)


def estadisticas_varias(envolventes: list[bytes], umbral: float, histeresis: float,
                        suavizado_ms: int = 60, paso_ms: int = 20) -> Estadisticas:
    """Las mismas estadísticas sumando varias canciones (los ataques no cruzan de una a otra)."""
    total = _Conteos()
    for niveles in envolventes:
        total.sumar(_contar(niveles, umbral, histeresis, suavizado_ms, paso_ms))
    return _resumir(total, umbral, histeresis, canciones=len(envolventes), paso_ms=paso_ms)


# ── la canción completa ──────────────────────────────────────────────────────

@dataclass(frozen=True)
class Informe:
    guia: str
    mezcla: str
    duracion_guia_ms: int
    duracion_mezcla_ms: int
    desfase: Desfase
    estadisticas: tuple[Estadisticas, ...]

    def texto(self) -> str:
        d = self.desfase
        tarde = "DESPUÉS" if d.ms >= 0 else "ANTES"
        lineas = [
            f"guía {self.duracion_guia_ms / 1000:.1f} s · mezcla {self.duracion_mezcla_ms / 1000:.1f} s",
            f"desfase medido: la mezcla suena {abs(d.ms):.0f} ms {tarde} que la guía "
            f"(ataques; por la envolvente cruda: {d.ms_envolvente:.0f} ms; pico ×{d.fuerza:.1f})",
            f"→ boca_adelanto_ms que compensa lo medido: {d.adelanto_sugerido_ms} "
            f"(a oído se decide entre {d.adelanto_sugerido_ms - 20}, {d.adelanto_sugerido_ms} y "
            f"{d.adelanto_sugerido_ms + 20}; lo que falte es el retardo de la salida, que no se mide)",
            "umbrales sobre la envolvente real de esta canción:",
        ]
        lineas += [f"  {e.texto()}" for e in self.estadisticas]
        return "\n".join(lineas)


def calibrar_cancion(guia: Path, mezcla: Path, candidatos: tuple[tuple[float, float], ...] = CANDIDATOS,
                     suavizado_ms: int = 60) -> Informe:
    """Mide UNA canción: su desfase guía↔mezcla y la tabla de umbrales sobre su envolvente real.

    La envolvente es la que mide la cocina (`cocina.envolvente`), no una parecida: es la que la
    escena va a leer, con su paso y su normalización.
    """
    pcm_guia = _pcm_mono(guia)
    pcm_mezcla = _pcm_mono(mezcla)
    dur_g = round(len(pcm_guia) * 1000 / FRECUENCIA)
    dur_m = round(len(pcm_mezcla) * 1000 / FRECUENCIA)
    try:
        env = envolvente_desde_wav(guia, dur_m)
    except Exception as e:
        raise CalibracionInvalida(f"la guía no dio envolvente: {e}") from e
    niveles = _boca.decodificar(env)
    desfase = medir_desfase(pcm_guia, pcm_mezcla)
    stats = tuple(estadisticas(niveles, u, h, suavizado_ms, env["paso_ms"]) for u, h in candidatos)
    return Informe(guia=str(guia), mezcla=str(mezcla), duracion_guia_ms=dur_g,
                   duracion_mezcla_ms=dur_m, desfase=desfase, estadisticas=stats)
