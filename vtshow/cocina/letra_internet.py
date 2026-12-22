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
import math
import re
import statistics
import time
from dataclasses import dataclass, field
from typing import Callable, Iterable, Iterator, Protocol

import httpx

from .. import __version__
from ..nucleo import boca as boca_mod
from . import letra_oida
from .alinear_voz import AlineacionFallida, Palabra
from .genero import mismo_artista, mismo_titulo
from .letra_oida import Contraste, Emparejado, Oida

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
# Tiempos puestos con lo que Whisper oyó (cuando la voz sola no basta, o la letra es de otra edición)
INLIER_S = 2.5                  # una palabra emparejada «apoya» el desfase común si está a esto de él
FRACCION_GLOBAL = 0.75          # con esta parte de las palabras apoyándolo, un solo desfase sirve para toda la canción
AJUSTE_VOZ_S = 1.5              # y la voz lo afina buscando a esto, a cada lado
PEGAR_S = 0.7                   # si no, cada línea se pega al comienzo de voz que tenga a esto
HUECO_LINEA_S = 0.4             # dos líneas no pueden empezar más juntas que esto
MIN_LINEAS_PUESTAS = 8          # si quedan menos líneas que estas, no vale la pena
MAX_CANDIDATAS = 5              # cuántas letras de cada búsqueda se prueban
# Alineación forzada contra la voz original: qué líneas quedaron mal puestas
DURA_MIN_S = 0.3                # una línea cantada no dura menos…
LETRAS_POR_S_MAX = 30           # …ni se canta más rápido que esto: si no, quedó amontonada (sobra en esta versión)
VOZ_BAJO_LINEA_MIN = 0.2        # y al menos esta parte de la línea tiene voz debajo
DISCREPA_MAX_S = 10.0           # ni empieza más lejos que esto de donde Whisper oyó sus palabras
FRACCION_PUESTAS_MIN = 0.5      # si queda menos de la mitad de la letra, esta letra no sirve
COLA_S = 0.3                    # la línea se queda un momento después de su última palabra

VOZ, TEXTO, FORZADA = "voz", "texto", "forzada"     # de dónde salieron los tiempos
Forzar = Callable[[list[str]], list[list[Palabra]]]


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
    misma_edicion: bool = True      # mismo título, artista y duración: la voz puede poner los tiempos ella sola
    artista: str = ""


@dataclass(frozen=True)
class Alineada:
    desfase_s: float
    puntaje: float
    pico: float                 # cuántas desviaciones robustas sobresale de los demás desfases
    lineas: list[dict]          # [{"inicio", "fin", "texto"}] en segundos
    contraste: Contraste | None = None   # lo que dijo la segunda señal (lo que Whisper sí oyó); None si no se le dio nada
    modo: str = VOZ                     # VOZ, TEXTO o FORZADA
    emparejado: Emparejado | None = None
    aviso: str = ""                     # si se quiso alinear con la voz original y no se pudo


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
    modo: str = ""                      # VOZ, TEXTO o "" si se rechaza
    emparejado: Emparejado | None = None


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
        """La letra sincronizada de ESA canción en esa duración, o None."""

    def candidatas(self, titulo: str, artista: str, duracion_s: float) -> Iterable[Encontrada]:
        """Las letras sincronizadas que podrían ser de la canción, de la más segura a la menos."""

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


_COLETILLA = re.compile(r"\([^()]*\)|\[[^\[\]]*\]")


def sin_coletillas(texto: str) -> str:
    """El título o artista sin lo que va entre paréntesis o corchetes («(cover IA)», «[En vivo]»): en LRCLIB no está."""
    limpio = " ".join(_COLETILLA.sub(" ", str(texto or "")).split())
    return limpio or str(texto or "").strip()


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

    def candidatas(self, titulo: str, artista: str, duracion_s: float) -> Iterator[Encontrada]:
        """Primero la de esta edición (título, artista y duración); luego la misma canción en otra duración; y al final
        el mismo título de cualquier artista, para los covers. Cada búsqueda se hace solo si la anterior no bastó."""
        self._limite = self.ahora() + self.max_s
        titulo, artista = sin_coletillas(titulo), sin_coletillas(artista)
        vistas: set = set()

        def nuevas(registros, **kw):
            buenas = [b for b in (self._registro(r, titulo, artista, duracion_s, **kw) for r in registros) if b]
            buenas.sort(key=lambda b: (not b.misma_edicion, abs(b.duracion_s - duracion_s), -len(b.entradas)))
            puestas = 0
            for b in buenas:
                clave = tuple((round(e.inicio_s), e.texto) for e in b.entradas)
                if clave not in vistas and puestas < MAX_CANDIDATAS:
                    vistas.add(clave)
                    puestas += 1
                    yield b

        if artista:
            exacta = self._pedir("get", track_name=titulo, artist_name=artista, duration=round(duracion_s))
            primera = list(nuevas([exacta]))
            yield from (b for b in primera if b.misma_edicion)
            hallados = self._pedir("search", track_name=titulo, artist_name=artista)
            resto = hallados if isinstance(hallados, list) else []
            yield from nuevas(resto)
            yield from (b for b in primera if not b.misma_edicion)
        hallados = self._pedir("search", track_name=titulo)
        if isinstance(hallados, list):
            yield from nuevas(hallados, cualquier_artista=True)

    def buscar(self, titulo: str, artista: str, duracion_s: float) -> Encontrada | None:
        """Solo la de esta edición (título, artista y duración), o None."""
        self._limite = self.ahora() + self.max_s
        exacta = self._pedir("get", track_name=titulo, artist_name=artista, duration=round(duracion_s))
        sirve = self._registro(exacta, titulo, artista, duracion_s)
        if sirve is not None and sirve.misma_edicion:
            return sirve
        hallados = self._pedir("search", track_name=titulo, artist_name=artista)
        if not isinstance(hallados, list):
            return None
        buenos = [b for b in (self._registro(r, titulo, artista, duracion_s) for r in hallados)
                  if b is not None and b.misma_edicion]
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
    def _es(r, titulo: str, artista: str, *, cualquier_artista: bool = False) -> bool:
        """Si el registro es de ESTA canción (o, con `cualquier_artista`, si lleva su título) y dice cuánto dura."""
        if not isinstance(r, dict) or r.get("instrumental") is True:
            return False
        dura = r.get("duration")
        nombre = r.get("trackName") if isinstance(r.get("trackName"), str) else r.get("name")
        if isinstance(dura, bool) or not isinstance(dura, (int, float)) or not dura > 0 or not isinstance(nombre, str) \
                or not isinstance(r.get("artistName"), str):
            return False
        return mismo_titulo(titulo, nombre) and (cualquier_artista or mismo_artista(artista, r["artistName"]))

    @classmethod
    def _registro(cls, r, titulo: str, artista: str, duracion_s: float, *,
                  cualquier_artista: bool = False) -> Encontrada | None:
        """Una respuesta de LRCLIB convertida, solo si tiene este título (y este artista, salvo `cualquier_artista`) y
        trae letra sincronizada de verdad. `misma_edicion` dice si además es del artista y dura lo de la mezcla."""
        if not cls._es(r, titulo, artista, cualquier_artista=cualquier_artista):
            return None
        sincronizada, dura = r.get("syncedLyrics"), r["duration"]
        if not isinstance(sincronizada, str):
            return None
        suyo = mismo_artista(artista, r["artistName"])
        entradas = parsear_lrc(sincronizada)
        textos = [e for e in entradas if e.texto]
        if len(textos) < MIN_LINEAS or textos[-1].inicio_s - textos[0].inicio_s < MIN_ABARCA_S:
            return None
        return Encontrada(entradas, float(dura), misma_edicion=suyo and abs(dura - duracion_s) <= TOLERANCIA_DURACION_S,
                          artista=r["artistName"])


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
    """Decide si la letra se puede usar y de dónde salen sus tiempos (`modo`). Nunca levanta LetraRechazada: el motivo
    va en `rechazo`.

    El texto de internet manda cuando es la letra de ESTA canción; lo que se cuida es que no sea ajena ni salga
    corrida:
      - VOZ: es la de esta edición, sus comienzos de línea caen en los de la voz, y lo que Whisper oyó ni la desmiente
        ni es otra cosa (aunque la voz encaje, una letra de otra canción no pasa).
      - TEXTO: la voz no basta (o es otra edición o un cover), pero lo que Whisper oyó está, en orden, dentro de la
        letra: es ella, y los tiempos se ponen con eso.
    Si no se cumple ninguna, no hay con qué comprobarla y no se usa."""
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

    desfase, puntaje, pico, p1, p2, contraste, emparejado = 0.0, 0.0, 0.0, 0.0, 0.0, None, None
    pares = [(e.inicio_s, e.texto) for e in letra.entradas if e.texto]
    if len(inicios_voz) < MIN_LINEAS:
        voz = "la voz casi no tiene comienzos claros con los cuales comparar"
    else:
        desfase, puntaje, pico = _mejor(inicios_voz, lineas)
        mitad = len(lineas) // 2
        _, p1, _ = _mejor(inicios_voz, lineas[:mitad], desfase, DERIVA_MAX_S)
        _, p2, _ = _mejor(inicios_voz, lineas[mitad:], desfase, DERIVA_MAX_S)
        voz = None
        if puntaje < PUNTAJE_MIN or pico < PICO_MIN:
            voz = f"no encaja con la voz (puntaje {puntaje:.2f}, pico {pico:.1f})"
        elif min(p1, p2) < PUNTAJE_MITAD_MIN:
            voz = (f"no es la misma edición: con el desfase {desfase:+.1f} s la primera mitad encaja "
                   f"{p1:.2f} y la segunda {p2:.2f}")
    if oidas:
        try:                            # lo que Whisper oyó es una ayuda: si falla, vale la voz sola, como antes de ella
            emparejado = letra_oida.emparejar(pares, oidas)
            if letra.misma_edicion and len(inicios_voz) >= MIN_LINEAS:
                contraste = letra_oida.contrastar(pares, oidas, desfase)
        except Exception:
            log.exception("la segunda señal de la letra (lo que Whisper oyó) falló; se usa solo la voz")

    contradice = contraste is not None and contraste.veredicto == letra_oida.CONTRADICE
    es_esta = emparejado is not None and emparejado.es_esta_letra
    ajena = emparejado is not None and emparejado.es_otra_letra
    modo, rechazo = "", None
    if letra.misma_edicion and voz is None and not contradice and not ajena:
        modo = VOZ
    elif es_esta:
        modo = TEXTO
    elif contradice and voz is None:
        rechazo = (f"lo que Whisper oyó no coincide con esta letra con el desfase {desfase:+.1f} s (coincide "
                   f"{contraste.coincidencia:.0%}) y sí con {contraste.desfase_texto_s:+.1f} s "
                   f"({contraste.coincidencia_texto:.0%})")
    else:
        oido = (f"de {emparejado.palabras} palabras que Whisper oyó, solo {emparejado.apoyadas} están en ella"
                if emparejado is not None else "no hay transcripción con qué compararla")
        porque = (voz or "lo que Whisper oyó es otra cosa") if letra.misma_edicion else "es de otra duración o de otro artista"
        rechazo = f"{porque}; {oido}"
    return Evaluacion(desfase, puntaje, pico, (p1, p2), contraste, voz, rechazo, niveles, paso, modo, emparejado)


def alinear(letra: Encontrada, boca: dict, duracion_ms: int, oidas: list[Oida] | None = None,
            forzar: Forzar | None = None) -> Alineada:
    """La letra con los tiempos de ESTA canción, o LetraRechazada con el porqué (ver `evaluar`).

    `evaluar` dice si la letra es de esta canción. Los tiempos los pone, si se da `forzar`, la alineación forzada contra
    la voz original (línea por línea y palabra por palabra); si no la hay o falla, la voz o lo que Whisper oyó."""
    ev = evaluar(letra, boca, duracion_ms, oidas)
    if ev.rechazo is not None:
        raise LetraRechazada(ev.rechazo)
    dura_s = duracion_ms / 1000.0
    aviso = ""
    if forzar is not None:
        texto = [e for e in letra.entradas if e.texto]
        try:
            puestas = forzar([e.texto for e in texto])
        except AlineacionFallida as e:
            log.warning("no pude alinear la letra con la voz original: %s", e)
            aviso = f"no pude alinearla con la voz original ({e}): tiempos aproximados"
        else:
            lineas = _sobre_la_voz_original(texto, puestas, ev.niveles, ev.paso_s, dura_s, ev.emparejado)
            return Alineada(0.0, ev.puntaje, ev.pico, lineas, ev.contraste, FORZADA, ev.emparejado)
    desfase, entradas = ev.desfase_s, letra.entradas
    if ev.modo == TEXTO:
        desfase, entradas = _tiempos_por_texto(letra.entradas, ev.emparejado,
                                               _inicios_de_voz(ev.niveles, ev.paso_s), dura_s)
    lineas = _lineas(entradas, ev.niveles, ev.paso_s, desfase if ev.modo == VOZ else 0.0, dura_s)
    if ev.modo == TEXTO and len(lineas) < MIN_LINEAS_PUESTAS:
        raise LetraRechazada(f"con lo que Whisper oyó solo se pudieron colocar {len(lineas)} líneas")
    return Alineada(desfase, ev.puntaje, ev.pico, lineas, ev.contraste, ev.modo, ev.emparejado, aviso)


def _sobre_la_voz_original(texto: list[Entrada], puestas: list[list[Palabra]], niveles: bytes, paso: float,
                           dura_s: float, emparejado: Emparejado | None) -> list[dict]:
    """Las líneas en los tiempos de la alineación forzada, sin las que quedaron mal puestas. La alineación coloca TODO
    el texto aunque sobre: lo que esta versión no canta sale amontonado, sin voz debajo o lejos de donde se oyó.
    Cada línea lleva además `palabras` ([[posición en el texto, inicio, fin]]) para partirla si es larga."""
    voz = _segmentos_de_voz(niveles, paso)
    oidas: dict[int, list[float]] = {}                 # línea → dónde dice lo oído que empieza
    for a in emparejado.anclas if emparejado else []:
        oidas.setdefault(a.linea, []).append(a.t_oida_s - (a.t_letra_s - texto[a.linea].inicio_s))
    lineas: list[dict] = []
    previo = -math.inf
    for n, (entrada, palabras) in enumerate(zip(texto, puestas)):
        if not palabras:
            continue
        ini, fin = max(0.0, palabras[0].inicio_s), min(palabras[-1].fin_s, dura_s)
        if fin - ini < max(DURA_MIN_S, len(entrada.texto) / LETRAS_POR_S_MAX) or ini < previo + HUECO_LINEA_S:
            continue
        if sum(max(0.0, min(fin, b) - max(ini, a)) for a, b in voz) < VOZ_BAJO_LINEA_MIN * (fin - ini):
            continue
        if n in oidas and abs(ini - statistics.median(oidas[n])) > DISCREPA_MAX_S:
            continue
        marcas, pos = [], 0
        for p in palabras:
            marcas.append([pos, round(p.inicio_s, 3), round(p.fin_s, 3)])
            pos += p.largo
        lineas.append({"inicio": round(ini, 3), "fin": fin, "texto": " ".join(entrada.texto.split()), "palabras": marcas})
        previo = ini
    if len(lineas) < max(MIN_LINEAS_PUESTAS, FRACCION_PUESTAS_MIN * len(texto)):
        raise LetraRechazada(f"sobre la voz original solo se pudieron colocar {len(lineas)} de {len(texto)} líneas")
    for k, linea in enumerate(lineas):
        siguiente = lineas[k + 1]["inicio"] if k + 1 < len(lineas) else dura_s
        linea["fin"] = round(min(linea["fin"] + COLA_S, siguiente, dura_s), 3)
    return lineas


def elegir(candidatas: Iterable[Encontrada], boca: dict, duracion_ms: int, oidas: list[Oida] | None = None,
           forzar: Forzar | None = None) -> tuple[Encontrada, Alineada] | None:
    """La primera candidata que se puede usar. None si no hubo ninguna; LetraRechazada, con el porqué de la primera (la
    más parecida a lo pedido), si ninguna sirve."""
    primero: LetraRechazada | None = None
    for letra in candidatas:
        try:
            return letra, alinear(letra, boca, duracion_ms, oidas, forzar)
        except LetraRechazada as e:
            primero = primero or e
    if primero is not None:
        raise primero
    return None


def _tiempos_por_texto(entradas: list[Entrada], emparejado: Emparejado, inicios_voz: list[float],
                       dura_s: float) -> tuple[float, list[Entrada]]:
    """(desfase típico, las entradas ya en el tiempo de esta mezcla) a partir de las palabras que se oyeron.

    Si casi todas piden el mismo desfase, es la misma grabación corrida: se corre entera (afinando con la voz). Si no,
    es otra versión: cada línea con palabras oídas toma su propio desfase, las de en medio toman el de su vecina y las
    que no caben (un coro que esta versión no canta) se quitan."""
    desfases = sorted(a.t_oida_s - a.t_letra_s for a in emparejado.anclas)
    comun = desfases[len(desfases) // 2]
    texto = [k for k, e in enumerate(entradas) if e.texto]
    if sum(abs(d - comun) <= INLIER_S for d in desfases) >= FRACCION_GLOBAL * len(desfases):
        if inicios_voz:
            fino, puntaje, _ = _mejor(inicios_voz, [entradas[k].inicio_s for k in texto], comun, AJUSTE_VOZ_S)
            if puntaje >= PUNTAJE_MITAD_MIN:
                comun = fino
        movidas = [Entrada(e.inicio_s + comun, e.texto) for e in entradas]
        return comun, [e for e in movidas if -0.5 <= e.inicio_s < dura_s - 0.5]

    por_linea: dict[int, list[float]] = {}
    for a in emparejado.anclas:
        por_linea.setdefault(a.linea, []).append(a.t_oida_s - a.t_letra_s)
    propio: dict[int, float] = {}                      # posición entre las líneas con texto → su desfase
    for n in por_linea:
        cerca = sorted(d for m in (n - 1, n, n + 1) for d in por_linea.get(m, []))
        propio[n] = cerca[len(cerca) // 2]

    inicio: dict[int, float] = {}
    previo = -math.inf
    for n in sorted(propio):                           # primero las que se oyeron: mandan sobre las demás
        t = entradas[texto[n]].inicio_s + propio[n]
        if t >= previo + HUECO_LINEA_S and -0.5 <= t < dura_s - 0.5:
            inicio[n] = previo = t
    if not inicio:
        return comun, []
    fijas = sorted(inicio)
    for n, k in enumerate(texto):                      # las demás, donde quepan entre sus vecinas
        if n in inicio:
            continue
        antes = next((m for m in reversed(fijas) if m < n), None)
        despues = next((m for m in fijas if m > n), None)
        desde = max((inicio[m] for m in inicio if m < n), default=-math.inf)
        hasta = min((inicio[m] for m in inicio if m > n), default=math.inf)
        for m in (antes, despues):
            if m is None:
                continue
            t = entradas[k].inicio_s + propio[m]
            if desde + HUECO_LINEA_S <= t <= hasta - HUECO_LINEA_S and -0.5 <= t < dura_s - 0.5:
                inicio[n] = t
                break

    out: list[Entrada] = []
    previo, corrimiento = -math.inf, None
    for k, e in enumerate(entradas):
        if not e.texto:                                # la pausa se corre como la línea que cierra
            if corrimiento is not None and previo < e.inicio_s + corrimiento < dura_s:
                out.append(Entrada(e.inicio_s + corrimiento, ""))
            continue
        n = texto.index(k)
        if n not in inicio:
            corrimiento = None
            continue
        t = inicio[n]
        corrimiento = t - e.inicio_s
        pos = bisect.bisect_left(inicios_voz, t)
        junto = min((v for v in inicios_voz[max(0, pos - 1):pos + 1] if abs(v - t) <= PEGAR_S),
                    key=lambda v: abs(v - t), default=None)
        if junto is not None and junto >= previo + HUECO_LINEA_S:
            t = junto
        previo = t = max(t, previo + HUECO_LINEA_S)
        out.append(Entrada(max(0.0, t), e.texto))
    out.sort(key=lambda e: e.inicio_s)
    return comun, out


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
