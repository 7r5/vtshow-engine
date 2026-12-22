"""La letra de la canción, buscada en internet (LRCLIB) y alineada con la voz en vez de transcrita a ciegas.

Por qué: Whisper no reconoce bien el canto (en la primera canción real transcribió 3:45 de 6:49 en 6 bloques de hasta
47 s). LRCLIB (https://lrclib.net, abierta y sin llave) trae la letra con el tiempo de cada línea (formato LRC); esos
tiempos son los de la grabación original y el video de YouTube puede traer unos segundos de más o de menos al
principio. Por eso NO se cree el LRC tal cual: se **alinea con la voz de esta canción** (la envolvente que ya mide
la cocina) buscando el desfase que mejor encaja las líneas con los momentos en que se canta, y se descarta si no
encaja bien o si el desfase no es el mismo al principio y al final (otra versión, otra edición).

Una segunda señal, independiente de la envolvente, confirma o desmiente el desfase: lo que Whisper sí oyó de esta
canción, con sus tiempos (`letra_oida.py`, #59). Si el texto oído coincide claramente mejor con OTRO desfase, la letra
se descarta aunque la envolvente la aceptara; si Whisper oyó poco o nada, vale solo la envolvente, como siempre.

Qué sale de aquí: `{"lineas": [{"inicio", "fin", "texto"}]}` en segundos, el mismo formato que la cocina, para pasar
por `letra.a_milisegundos`. La letra no se guarda en ningún archivo: va a la base del personaje, como la que
transcribía la cocina. Derechos: LRCLIB no declara una licencia para las letras (son de sus autores y de quien las
subió); se puede apagar con `letra_por_internet: false`. Cortesía: User-Agent propio (el contacto, opcional, sale de la
configuración; nunca se inventa), peticiones espaciadas y se respeta `Retry-After`. A internet solo salen el título, el
artista y la duración de la canción, nunca nada del proyecto.
"""
from __future__ import annotations

import bisect
import logging
import re
import statistics
import time
from dataclasses import dataclass, field
from typing import Callable, Protocol

import httpx

from .. import __version__
from ..nucleo import boca as boca_mod
from . import letra_oida
from .genero import mismo_artista, mismo_titulo
from .letra_oida import Contraste, Oida

log = logging.getLogger("vtshow.cocina")
URL = "https://lrclib.net/api"
TOLERANCIA_DURACION_S = 3.0     # la grabación de LRCLIB y la mezcla duran lo mismo (±): si no, es otra versión
MIN_LINEAS = 16                 # con menos líneas no hay con qué distinguir un encaje real de una casualidad
MIN_ABARCA_S = 20.0

MAX_DESFASE_S = 15.0            # hasta cuánto se busca el desfase entre el LRC y esta mezcla
VENTANA_S = 0.4                 # un comienzo de línea a menos de esto de un comienzo de voz cuenta (más cerca, más)
SILENCIO_S, MIN_VOZ_S = 0.15, 0.12   # qué es un «comienzo de voz»: suena ≥ MIN_VOZ_S tras un silencio ≥ SILENCIO_S
PUNTAJE_MIN = 0.40              # de 0 a 1: qué tanto coinciden los comienzos de línea con los de voz
PICO_MIN = 6.0                  # y cuánto sobresale ese desfase de los demás, en desviaciones robustas (MAD) sobre la mediana:
                                # una letra ajena da 2–4, una buena 7 o más; sin pico claro no hay alineación
PUNTAJE_MITAD_MIN = 0.30        # lo mismo en cada mitad de la canción por separado, buscando a ±DERIVA_MAX_S del desfase
DERIVA_MAX_S = 1.0              # cuánto puede moverse el desfase de una mitad a otra (otra edición o velocidad se rechaza)
FIN_MAX_S = 12.0
HUECO_FIN_S = 0.8               # un silencio así cierra la línea; uno menor (una respiración) no


class LetraNoDisponible(Exception):
    """No se pudo consultar (red, límite del servicio, respuesta rara). Quien llama lo avisa; nunca falla la canción."""


class LetraRechazada(Exception):
    """Hay una letra, pero no encaja con la voz de esta canción: no se usa."""


@dataclass(frozen=True)
class Entrada:
    inicio_s: float
    texto: str                  # "" = marca de pausa (fin de la línea anterior)


@dataclass(frozen=True)
class Encontrada:
    entradas: list[Entrada]
    duracion_s: float
    fuente: str = "LRCLIB"


@dataclass(frozen=True)
class Alineada:
    desfase_s: float
    puntaje: float
    pico: float                 # cuántas desviaciones robustas sobresale de los demás desfases
    lineas: list[dict]          # [{"inicio", "fin", "texto"}] en segundos
    contraste: Contraste | None = None   # lo que dijo la segunda señal (lo que Whisper sí oyó); None si no se le dio nada


@dataclass(frozen=True)
class Evaluacion:
    """TODOS los números de una alineación, se acepte o no (`alinear` decide con ellos; la medición en la PC los cuenta).
    `rechazo` es el motivo con que la rechazan hoy la envolvente y, si Whisper oyó, el texto; None = se acepta.
    `rechazo_voz` es el de la envolvente sola (None = la envolvente sola la aceptaría)."""
    desfase_s: float
    puntaje: float
    pico: float
    mitades: tuple[float, float]        # puntaje de cada mitad de la canción, buscando a ±DERIVA_MAX_S del desfase
    contraste: Contraste | None
    rechazo_voz: str | None
    rechazo: str | None
    niveles: bytes | None = field(default=None, repr=False)
    paso_s: float = field(default=0.02, repr=False)


@dataclass(frozen=True)
class Referencia:
    """Las grabaciones conocidas de una canción: cuánto duran y sus letras con tiempos (#173)."""
    duraciones: tuple[float, ...]
    letras: tuple[Encontrada, ...]      # las de duración más típica primero

    @property
    def tipica_s(self) -> float:
        return statistics.median(self.duraciones)


class Letras(Protocol):
    def buscar(self, titulo: str, artista: str, duracion_s: float) -> Encontrada | None:
        """La letra sincronizada de ESA canción, o None si no hay una de fiar."""

    def referencia(self, titulo: str, artista: str) -> Referencia | None:
        """Las grabaciones de ESA canción, duren lo que duren; None si no se conoce ninguna."""


# ── el formato LRC ──────────────────────────────────────────────────

_MARCAS = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
_INICIO = re.compile(r"^(?:\s*\[\d{1,3}:\d{2}(?:[.:]\d{1,3})?\])+")
_PALABRA = re.compile(r"<\d{1,3}:\d{2}(?:[.:]\d{1,3})?>")
_AJUSTE = re.compile(r"^\s*\[offset:\s*([+-]?\d+)\s*\]\s*$", re.IGNORECASE)


def parsear_lrc(texto: str) -> list[Entrada]:
    """Las entradas de un LRC, en orden. `[offset:+250]` se aplica (positivo = la letra sale antes, como manda el
    formato); las etiquetas `[ar:…]`, `[ti:…]` se ignoran; las líneas sin letra (o solo símbolos como «♪») son pausas."""
    ajuste_s = 0.0
    entradas: list[tuple[float, int, str]] = []
    for n, linea in enumerate(str(texto).splitlines()):
        m = _AJUSTE.match(linea)
        if m:
            ajuste_s = int(m.group(1)) / 1000.0
            continue
        cabeza = _INICIO.match(linea)
        if not cabeza:
            continue
        resto = _PALABRA.sub("", linea[cabeza.end():])
        resto = " ".join(resto.split())
        if not re.search(r"\w", resto):
            resto = ""
        for mm in _MARCAS.finditer(cabeza.group(0)):
            frac = mm.group(3)
            t = int(mm.group(1)) * 60 + int(mm.group(2)) + (int(frac) / 10 ** len(frac) if frac else 0.0)
            entradas.append((t, n, resto))
    entradas.sort(key=lambda e: (e[0], e[1]))
    return [Entrada(max(0.0, t - ajuste_s), texto) for t, _, texto in entradas]


# ── el servicio ─────────────────────────────────────────────────────

class LetrasLRCLIB:
    def __init__(self, *, contacto: str | None = None, cliente: httpx.Client | None = None, timeout_s: float = 10.0,
                 espera_s: float = 0.5, max_retry_s: float = 10.0, max_s: float = 30.0,
                 dormir: Callable[[float], None] = time.sleep, ahora: Callable[[], float] = time.monotonic):
        agente = f"vtshow-cocina/{__version__}" + (f" ( {contacto} )" if contacto else "")
        self.http = cliente or httpx.Client(timeout=timeout_s)
        self.cabeceras = {"User-Agent": agente, "Accept": "application/json"}
        self.espera_s, self.max_retry_s, self.max_s = espera_s, max_retry_s, max_s
        self.dormir, self.ahora = dormir, ahora
        self._ultimo: float | None = None
        self._limite = 0.0

    def _pedir(self, ruta: str, **params):
        """El JSON de la respuesta; None si el servicio dice que no existe (404)."""
        for _ in range(3):
            if self.ahora() > self._limite:
                raise LetraNoDisponible("LRCLIB tardó demasiado")
            if self._ultimo is not None:
                falta = self.espera_s - (self.ahora() - self._ultimo)
                if falta > 0:
                    self.dormir(falta)
            self._ultimo = self.ahora()
            try:
                r = self.http.get(f"{URL}/{ruta}", params=params, headers=self.cabeceras)
            except httpx.HTTPError as e:
                raise LetraNoDisponible(f"no pude hablar con LRCLIB: {e.__class__.__name__}") from e
            if r.status_code == 404:
                return None
            if r.status_code in (429, 503):
                try:
                    espera = float(r.headers.get("Retry-After", "") or 3.0)
                except ValueError:
                    espera = 3.0
                self.dormir(min(max(espera, 0.0), self.max_retry_s))
                continue
            if r.status_code != 200:
                raise LetraNoDisponible(f"LRCLIB respondió {r.status_code}")
            try:
                return r.json()
            except ValueError as e:
                raise LetraNoDisponible("LRCLIB respondió algo que no es JSON") from e
        raise LetraNoDisponible("LRCLIB está limitando las peticiones")

    def buscar(self, titulo: str, artista: str, duracion_s: float) -> Encontrada | None:
        self._limite = self.ahora() + self.max_s
        exacta = self._pedir("get", track_name=titulo, artist_name=artista, duration=round(duracion_s))
        sirve = self._registro(exacta, titulo, artista, duracion_s)
        if sirve is not None:
            return sirve
        hallados = self._pedir("search", track_name=titulo, artist_name=artista)
        if not isinstance(hallados, list):
            return None
        buenos = [b for b in (self._registro(r, titulo, artista, duracion_s) for r in hallados) if b is not None]
        # la que dura lo mismo que la mezcla; a igualdad, la de más líneas
        return min(buenos, key=lambda b: (abs(b.duracion_s - duracion_s), -len(b.entradas)), default=None)

    def referencia(self, titulo: str, artista: str) -> Referencia | None:
        self._limite = self.ahora() + self.max_s
        hallados = self._pedir("search", track_name=titulo, artist_name=artista)
        if not isinstance(hallados, list):
            return None
        esta = [r for r in hallados if self._es(r, titulo, artista)]
        duraciones = tuple(float(r["duration"]) for r in esta)
        if not duraciones:
            return None
        tipica = statistics.median(duraciones)
        letras = [x for x in (self._registro(r, titulo, artista, float(r["duration"])) for r in esta) if x]
        return Referencia(duraciones, tuple(sorted(letras, key=lambda x: (abs(x.duracion_s - tipica), -len(x.entradas)))))

    @staticmethod
    def _es(r, titulo: str, artista: str) -> bool:
        """Si el registro es de ESTA canción y dice cuánto dura."""
        if not isinstance(r, dict) or r.get("instrumental") is True:
            return False
        dura = r.get("duration")
        nombre = r.get("trackName") if isinstance(r.get("trackName"), str) else r.get("name")
        if isinstance(dura, bool) or not isinstance(dura, (int, float)) or not dura > 0 or not isinstance(nombre, str) \
                or not isinstance(r.get("artistName"), str):
            return False
        return mismo_titulo(titulo, nombre) and mismo_artista(artista, r["artistName"])

    @classmethod
    def _registro(cls, r, titulo: str, artista: str, duracion_s: float) -> Encontrada | None:
        """Una respuesta de LRCLIB convertida, solo si ES esta canción y trae letra sincronizada de verdad."""
        if not cls._es(r, titulo, artista):
            return None
        sincronizada, dura = r.get("syncedLyrics"), r["duration"]
        if not isinstance(sincronizada, str) or abs(dura - duracion_s) > TOLERANCIA_DURACION_S:
            return None
        entradas = parsear_lrc(sincronizada)
        textos = [e for e in entradas if e.texto]
        if len(textos) < MIN_LINEAS or textos[-1].inicio_s - textos[0].inicio_s < MIN_ABARCA_S:
            return None
        return Encontrada(entradas, float(dura))


# ── alinear con la voz ──────────────────────────────────────────────

def _inicios_de_voz(niveles: bytes, paso: float) -> list[float]:
    """Los segundos en que la voz EMPIEZA: suena (≥ MIN_VOZ_S) después de un silencio (≥ SILENCIO_S). Es lo que un
    humano marca como el comienzo de una línea cantada; un destello suelto no cuenta."""
    inicios, i, n = [], 0, len(niveles)
    silencio = SILENCIO_S + paso                    # el principio de la canción cuenta como silencio previo
    while i < n:
        if niveles[i] > 0:
            j = i
            while j < n and niveles[j] > 0:
                j += 1
            if (j - i) * paso >= MIN_VOZ_S:
                if silencio >= SILENCIO_S:
                    inicios.append(i * paso)
                silencio = 0.0
            else:
                silencio += (j - i) * paso                   # un destello suelto no rompe el silencio
            i = j
        else:
            silencio += paso
            i += 1
    return inicios


def _puntaje(inicios_voz: list[float], lineas: list[float], desfase: float) -> float:
    """Cuántos comienzos de línea (con `desfase`) caen sobre un comienzo de voz: 1 si encima, 0 si a ≥ VENTANA_S."""
    total = 0.0
    for a in lineas:
        k = bisect.bisect_left(inicios_voz, a + desfase)
        cerca = min((abs(inicios_voz[j] - (a + desfase)) for j in (k - 1, k) if 0 <= j < len(inicios_voz)), default=VENTANA_S)
        total += max(0.0, 1.0 - cerca / VENTANA_S)
    return total / len(lineas)


def _mejor(inicios_voz, lineas, centro: float = 0.0, radio: float = MAX_DESFASE_S, paso: float = 0.02) -> tuple[float, float, float]:
    """(desfase, puntaje, pico) buscando en centro ± radio; el pico es cuánto sobresale el mejor puntaje de la mediana
    de todos, en desviaciones robustas (1.4826 × MAD)."""
    pasos = round(radio / paso)
    puntajes = [(_puntaje(inicios_voz, lineas, centro + k * paso), k) for k in range(-pasos, pasos + 1)]
    mejor, k = max(puntajes, key=lambda x: (x[0], -abs(x[1])))
    orden = sorted(p for p, _ in puntajes)
    mediana = orden[len(orden) // 2]
    mad = sorted(abs(p - mediana) for p in orden)[len(orden) // 2]
    return centro + k * paso, mejor, (mejor - mediana) / max(1.4826 * mad, 0.01)


def evaluar(letra: Encontrada, boca: dict, duracion_ms: int, oidas: list[Oida] | None = None) -> Evaluacion:
    """Mide cómo encaja la letra con la voz de ESTA canción (y con lo que Whisper oyó, si se da) y dice qué decide
    cada señal. Nunca levanta LetraRechazada: el motivo va en `rechazo`."""
    def sin_numeros(motivo: str) -> Evaluacion:
        return Evaluacion(0.0, 0.0, 0.0, (0.0, 0.0), None, motivo, motivo)

    try:
        niveles = boca_mod.validar(boca, duracion_ms)
    except boca_mod.BocaInvalida as e:
        return sin_numeros(f"la envolvente de la voz no sirve para validarla: {e}")
    paso = boca["paso_ms"] / 1000.0
    inicios_voz = _inicios_de_voz(niveles, paso)
    lineas = [e.inicio_s for e in letra.entradas if e.texto]
    if len(lineas) < MIN_LINEAS:
        return sin_numeros("la letra tiene muy pocas líneas")
    if len(inicios_voz) < MIN_LINEAS:
        return sin_numeros("la voz casi no tiene comienzos claros con los cuales comparar")
    desfase, puntaje, pico = _mejor(inicios_voz, lineas)
    mitad = len(lineas) // 2
    _, p1, _ = _mejor(inicios_voz, lineas[:mitad], desfase, DERIVA_MAX_S)
    _, p2, _ = _mejor(inicios_voz, lineas[mitad:], desfase, DERIVA_MAX_S)
    contraste = None
    if oidas:
        try:
            contraste = letra_oida.contrastar([(e.inicio_s, e.texto) for e in letra.entradas if e.texto], oidas, desfase)
        except Exception:               # la segunda señal es una ayuda: si falla, vale la voz sola, como antes de ella
            log.exception("la segunda señal de la letra (lo que Whisper oyó) falló; se usa solo la voz")
    voz = None
    if puntaje < PUNTAJE_MIN or pico < PICO_MIN:
        voz = f"no encaja con la voz (puntaje {puntaje:.2f}, pico {pico:.1f})"
    elif min(p1, p2) < PUNTAJE_MITAD_MIN:
        voz = (f"no es la misma edición: con el desfase {desfase:+.1f} s la primera mitad encaja "
               f"{p1:.2f} y la segunda {p2:.2f}")
    texto = None
    if voz is None and contraste is not None and contraste.veredicto == letra_oida.CONTRADICE:
        texto = (f"lo que Whisper oyó no coincide con esta letra con el desfase {desfase:+.1f} s (coincide "
                 f"{contraste.coincidencia:.0%}) y sí con {contraste.desfase_texto_s:+.1f} s ({contraste.coincidencia_texto:.0%})")
    return Evaluacion(desfase, puntaje, pico, (p1, p2), contraste, voz, voz or texto, niveles, paso)


def alinear(letra: Encontrada, boca: dict, duracion_ms: int, oidas: list[Oida] | None = None) -> Alineada:
    """Encaja la letra con la voz de ESTA canción o levanta LetraRechazada con el porqué.

    Se busca el desfase con que más comienzos de línea del LRC coinciden con comienzos de voz. Para creerlo hace falta que
    sobresalga de los demás desfases (un pico claro) y que valga igual en la primera y en la segunda mitad de la canción
    (si el LRC es de otra edición o de otra velocidad, uno de los dos se desfasa). Si se dan las palabras que Whisper sí
    oyó (`oidas`), además no se acepta una letra que el texto oído desmiente (coincide claramente mejor con otro
    desfase): ver `letra_oida.py`."""
    ev = evaluar(letra, boca, duracion_ms, oidas)
    if ev.rechazo is not None:
        raise LetraRechazada(ev.rechazo)
    return Alineada(ev.desfase_s, ev.puntaje, ev.pico, _lineas(letra.entradas, ev.niveles, ev.paso_s, ev.desfase_s,
                                                              duracion_ms / 1000.0), ev.contraste)


def _segmentos_de_voz(niveles: bytes, paso: float) -> list[tuple[float, float]]:
    """(desde, hasta) en segundos de cada tramo en que se canta: sin destellos sueltos (< MIN_VOZ_S) y juntando los
    silencios de menos de HUECO_FIN_S (una respiración no cierra la línea)."""
    tramos, i, n = [], 0, len(niveles)
    while i < n:
        if niveles[i] > 0:
            j = i
            while j < n and niveles[j] > 0:
                j += 1
            if (j - i) * paso >= MIN_VOZ_S:
                if tramos and i * paso - tramos[-1][1] < HUECO_FIN_S:
                    tramos[-1] = (tramos[-1][0], j * paso)
                else:
                    tramos.append((i * paso, j * paso))
            i = j
        else:
            i += 1
    return tramos


def _lineas(entradas: list[Entrada], niveles: bytes, paso: float, desfase: float, dura_s: float) -> list[dict]:
    voz, out = _segmentos_de_voz(niveles, paso), []
    for k, e in enumerate(entradas):
        if not e.texto:
            continue
        ini = max(0.0, e.inicio_s + desfase)
        sig = entradas[k + 1].inicio_s + desfase if k + 1 < len(entradas) else dura_s
        tope = min(sig, ini + FIN_MAX_S, dura_s)
        if k + 1 < len(entradas) and not entradas[k + 1].texto:       # el LRC dice dónde acaba la línea
            fin = min(tope, max(ini + 0.5, entradas[k + 1].inicio_s + desfase))
        else:                                                         # si no, donde la voz se calla
            tramo = next((t for t in voz if t[0] <= ini + VENTANA_S and t[1] > ini), None)
            fin = min(tope, tramo[1]) if tramo else min(tope, ini + 2.0)
        out.append({"inicio": round(ini, 3), "fin": round(max(fin, ini + 0.5), 3), "texto": e.texto})
    return out
