"""La segunda señal para creer una letra de internet: lo que Whisper SÍ oyó de esta canción (#59).

Por qué: `letra_internet.alinear` solo mira la envolvente de la voz (cuándo se canta). Hay canciones donde eso no basta
(frases cantadas sin pausa: el «comienzo de voz» no se ve) y la cocina ya trae, de todos modos, una segunda
fuente independiente: lo que Whisper transcribió, mal o bien, con sus tiempos. Whisper falla mucho cantando, pero
lo poco que acierta está donde se canta: si las palabras que oyó aparecen en la letra de internet JUSTO donde el
desfase de la envolvente las pone, y no con otros desfases, la letra es de esta canción.

Qué mide: cada palabra oída tiene su hora (repartida entre el inicio y el fin de su bloque) y cuenta si aparece en
alguna línea de la letra a ±MARGEN_S de esa hora, ya con el desfase. La COINCIDENCIA con un desfase es la fracción de
palabras oídas que cuentan. Las palabras comunes («que», «para») coinciden con cualquier letra, así que la
coincidencia sola no prueba nada: se compara contra la de los demás desfases (el mismo ruido, corrido de lugar) y solo
se cree si el desfase de la voz SOBRESALE (el «pico», en desviaciones robustas, como el de la envolvente).

Veredictos:
  - `confirma`: la coincidencia con el desfase de la voz es alta y sobresale de los demás desfases.
  - `contradice`: el texto coincide claramente mejor (VENTAJA_CONTRADICE más, y con pico) con OTRO desfase, más lejos
    que LLANURA_S: es otra edición o la envolvente se equivocó.
  - `no_confirma`: Whisper oyó bastante pero no se ve ni lo uno ni lo otro (o oyó mal: el canto es difícil).
  - `sin_datos`: Whisper oyó muy poco (menos de MIN_PALABRAS) para decir algo.

Nada de aquí guarda ni imprime texto de letras: solo cuentas y porcentajes. Los umbrales son PROVISIONALES: se fijan con
lo que mida `vtshow cocina medir-letra` en canciones reales (#59, #60).
"""
from __future__ import annotations

import bisect
import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher

MIN_PALABRAS = 30           # menos palabras oídas que esto y no se dice nada (Whisper casi no oyó canto)
MIN_LARGO = 3               # «a», «y», «de»: coinciden con todo; no cuentan
MAX_PALABRAS = 1500         # más oído que esto es un bucle o una transcripción absurda: se corta (cuesta tiempo, no aporta)
MAX_REPETIDA = 3            # un bloque idéntico más de estas veces es un bucle de Whisper («gracias por ver…»): no suma
MARGEN_S = 3.0              # una palabra oída cuenta si está en una línea a esto de su hora (los bloques de Whisper son flojos)
PASO_S = 0.5                # cada cuánto se prueba otro desfase
ALCANCE_S = 15.0            # hasta dónde se prueba, a cada lado del desfase de la voz
LLANURA_S = 4.0             # a esta distancia del desfase probado se deja de ser «el mismo pico» (y no cuenta como ruido)
COINCIDE_MIN = 0.35         # fracción mínima de palabras oídas que están en la letra con el desfase probado
PICO_TEXTO_MIN = 4.0        # y cuánto sobresale de los demás desfases (desviaciones robustas, MAD)
VENTAJA_CONTRADICE = 0.15   # para contradecir, el otro desfase debe coincidir al menos esto MÁS (0.15 = 15 puntos) que el de la voz
FIN_LINEA_MAX_S = 12.0      # una línea sin siguiente dura, a lo más, esto
PARECIDO_MIN = 0.8          # dos palabras de 5+ letras son «la misma» (Whisper oye casi igual) con este parecido
PISO_MAD = 0.03             # el ruido de los demás desfases nunca se toma por menos que esto (evita pico infinito)

APOYO_HUECO = 2             # una palabra emparejada solo cuenta si hay otra pareja a esto o menos en la letra Y en lo oído
COBERTURA_MIN = 0.30        # fracción de lo oído que está, en orden, en la letra, para decir que es la letra de esta canción
APOYADAS_MIN = 20           # y cuántas palabras, como mínimo
COBERTURA_AJENA = 0.10      # con MIN_PALABRAS oídas o más y menos que esto en la letra, es que es OTRA canción
PALABRA_S = 0.6             # lo que dura una palabra cantada, para repartir las de una línea

CONFIRMA, CONTRADICE, NO_CONFIRMA, SIN_DATOS = "confirma", "contradice", "no_confirma", "sin_datos"


@dataclass(frozen=True)
class Oida:
    """Un bloque que Whisper transcribió: (inicio, fin) en segundos de la mezcla y su texto."""
    inicio_s: float
    fin_s: float
    texto: str


@dataclass(frozen=True)
class Contraste:
    veredicto: str
    palabras: int                       # palabras oídas que cuentan
    coincidencia: float                 # de 0 a 1, con el desfase de la voz
    pico: float                         # cuánto sobresale ese desfase de los demás
    desfase_texto_s: float              # el desfase donde el texto coincide más
    coincidencia_texto: float
    pico_texto: float


def oidas_de(crudo) -> list[Oida]:
    """Los bloques utilizables de lo que dejó la cocina (`{"lineas": [{"inicio", "fin", "texto"}]}` en segundos).
    Lo que no tenga la forma esperada se salta: esto es una ayuda y nunca debe tumbar la entrega."""
    lineas = crudo.get("lineas") if isinstance(crudo, dict) else crudo
    if not isinstance(lineas, list):
        return []
    out = []
    for x in lineas:
        if not isinstance(x, dict) or not isinstance(x.get("texto"), str):
            continue
        a, b = x.get("inicio"), x.get("fin")
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0 for v in (a, b)):
            continue
        out.append(Oida(float(a), float(max(a, b)), x["texto"]))
    return out


def palabras(texto: str) -> list[str]:
    """Las palabras de un texto sin mayúsculas, acentos ni signos; las de menos de MIN_LARGO letras no cuentan."""
    t = unicodedata.normalize("NFKD", str(texto).casefold())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return [p for p in re.findall(r"[^\W_]+", t) if len(p) >= MIN_LARGO]


def _parecidas(a: str, b: str) -> bool:
    if a == b:
        return True
    if min(len(a), len(b)) < 5 or abs(len(a) - len(b)) > 2:
        return False
    s = SequenceMatcher(None, a, b)
    return s.real_quick_ratio() >= PARECIDO_MIN and s.quick_ratio() >= PARECIDO_MIN and s.ratio() >= PARECIDO_MIN


def _horas_de_las_palabras(oidas: list[Oida]) -> list[tuple[float, str]]:
    """(hora, palabra) de cada palabra oída: repartidas parejo entre el inicio y el fin de su bloque."""
    vistos: Counter = Counter()
    out = []
    for o in oidas:
        ps = palabras(o.texto)
        clave = " ".join(ps)
        vistos[clave] += 1
        if not ps or vistos[clave] > MAX_REPETIDA:
            continue
        for k, p in enumerate(ps):
            out.append((o.inicio_s + (k + 0.5) / len(ps) * (o.fin_s - o.inicio_s), p))
        if len(out) >= MAX_PALABRAS:
            return out[:MAX_PALABRAS]
    return out


def _medidor(lineas: list[tuple[float, list[str]]], oidas_h: list[tuple[float, str]]):
    """`coincidencia(desfase)`: qué fracción de las palabras oídas están en la letra donde ese desfase las pone."""
    inicios = [t for t, _ in lineas]
    finales = [min(inicios[k + 1] if k + 1 < len(inicios) else math.inf, inicios[k] + FIN_LINEA_MAX_S)
               for k in range(len(inicios))]
    # qué líneas contienen (o casi) cada palabra oída: se calcula una vez; por cada desfase solo se mira un rango de líneas
    en_lineas: dict[str, list[int]] = {}
    vocabulario: dict[str, list[int]] = {}
    for k, (_, ps) in enumerate(lineas):
        for p in set(ps):
            vocabulario.setdefault(p, []).append(k)
    for _, p in oidas_h:
        if p not in en_lineas:
            en_lineas[p] = sorted({k for v, ks in vocabulario.items() if _parecidas(p, v) for k in ks})
    horas = [(h, en_lineas[p]) for h, p in oidas_h]

    def coincidencia(d: float) -> float:
        cuentan = 0
        for h, ks in horas:
            if not ks:
                continue
            lo = bisect.bisect_right(finales, h - MARGEN_S - d)      # primera línea que aún no había terminado
            hi = bisect.bisect_left(inicios, h + MARGEN_S - d)       # primera línea que empieza tarde
            j = bisect.bisect_left(ks, lo)
            if j < len(ks) and ks[j] < hi:
                cuentan += 1
        return cuentan / len(horas)

    return coincidencia


def _pico(valores: dict[int, float], k: int) -> float:
    """Cuánto sobresale el valor de `k` de los desfases que no están a su lado (el ruido), en desviaciones robustas."""
    ruido = sorted(v for j, v in valores.items() if abs(j - k) * PASO_S > LLANURA_S)
    if not ruido:
        return 0.0
    mediana = ruido[len(ruido) // 2]
    mad = sorted(abs(v - mediana) for v in ruido)[len(ruido) // 2]
    return (valores[k] - mediana) / max(1.4826 * mad, PISO_MAD)


def _preparar(lineas: list[tuple[float, str]]) -> list[tuple[float, list[str]]]:
    return sorted(((t, palabras(txt)) for t, txt in lineas if palabras(txt)), key=lambda x: x[0])


def mejor_desfase(lineas: list[tuple[float, str]], oidas: list[Oida], desde_s: float, hasta_s: float) -> float | None:
    """El desfase (entre `desde_s` y `hasta_s`) con el que lo oído cae claramente en la letra; None si no se ve."""
    oidas_h, lineas_p = _horas_de_las_palabras(oidas), _preparar(lineas)
    if len(oidas_h) < MIN_PALABRAS or not lineas_p:
        return None
    coincidencia = _medidor(lineas_p, oidas_h)
    valores = {k: coincidencia(k * PASO_S) for k in range(round(desde_s / PASO_S), round(hasta_s / PASO_S) + 1)}
    # Con la holgura de MARGEN_S, varios desfases vecinos empatan: el bueno es el de en medio.
    empatados = sorted(j for j, v in valores.items() if v == max(valores.values()))
    k = empatados[len(empatados) // 2]
    return k * PASO_S if valores[k] >= COINCIDE_MIN and _pico(valores, k) >= PICO_TEXTO_MIN else None


def fraccion_en_la_letra(lineas: list[tuple[float, str]], oidas: list[Oida], antes_de_s: float) -> tuple[int, float]:
    """De lo oído antes de `antes_de_s`: cuántas palabras son y qué fracción aparece en algún lado de la letra."""
    vocabulario = {p for _, ps in _preparar(lineas) for p in ps}
    dichas = [p for h, p in _horas_de_las_palabras(oidas) if h < antes_de_s]
    estan = sum(1 for p in dichas if any(_parecidas(p, v) for v in vocabulario))
    return len(dichas), (estan / len(dichas) if dichas else 0.0)


def contrastar(lineas: list[tuple[float, str]], oidas: list[Oida], desfase_s: float) -> Contraste:
    """Qué dice lo que Whisper oyó de la letra `lineas` (inicio_s, texto; en el orden del LRC) con el desfase de la voz."""
    oidas_h = _horas_de_las_palabras(oidas)
    vacio = Contraste(SIN_DATOS, len(oidas_h), 0.0, 0.0, desfase_s, 0.0, 0.0)
    if len(oidas_h) < MIN_PALABRAS:
        return vacio
    lineas_p = _preparar(lineas)
    if not lineas_p:
        return vacio
    coincidencia = _medidor(lineas_p, oidas_h)
    pasos = round(ALCANCE_S / PASO_S)
    rejilla = [(desfase_s + k * PASO_S, k) for k in range(-pasos, pasos + 1)]
    valores = {k: coincidencia(d) for d, k in rejilla}

    k_texto = max(valores, key=lambda k: (valores[k], -abs(k)))
    c0, p0, c1, p1 = valores[0], _pico(valores, 0), valores[k_texto], _pico(valores, k_texto)
    if c0 >= COINCIDE_MIN and p0 >= PICO_TEXTO_MIN:
        veredicto = CONFIRMA
    elif (abs(k_texto) * PASO_S > LLANURA_S and c1 >= COINCIDE_MIN and p1 >= PICO_TEXTO_MIN
          and c1 - c0 >= VENTAJA_CONTRADICE):
        veredicto = CONTRADICE
    else:
        veredicto = NO_CONFIRMA
    return Contraste(veredicto, len(oidas_h), c0, p0, desfase_s + k_texto * PASO_S, c1, p1)


@dataclass(frozen=True)
class Ancla:
    """Una palabra de la letra que Whisper oyó: cuándo dice la letra que va y cuándo se oyó."""
    linea: int                          # posición de su línea entre las que se dieron
    t_letra_s: float
    t_oida_s: float


@dataclass(frozen=True)
class Emparejado:
    palabras: int                       # palabras oídas que cuentan
    apoyadas: int                       # las que están en la letra, en el mismo orden y junto a otra
    cobertura: float                    # apoyadas / palabras
    anclas: list[Ancla]

    @property
    def es_esta_letra(self) -> bool:
        return self.apoyadas >= APOYADAS_MIN and self.cobertura >= COBERTURA_MIN

    @property
    def es_otra_letra(self) -> bool:
        """Se oyó bastante para juzgar y casi nada está en ella. Entre las dos queda la duda (se oyó poco o mal)."""
        return self.palabras >= MIN_PALABRAS and self.cobertura < COBERTURA_AJENA


def _comun_en_orden(a: list[str], b: list[str]) -> list[tuple[int, int]]:
    """Las parejas (i, j) de la subsecuencia común más larga, contando como iguales las palabras parecidas."""
    iguales: dict[tuple[str, str], bool] = {}

    def igual(x: str, y: str) -> bool:
        r = iguales.get((x, y))
        if r is None:
            r = iguales[(x, y)] = _parecidas(x, y)
        return r

    n, m = len(a), len(b)
    largo = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        fila, abajo, x = largo[i], largo[i + 1], a[i]
        for j in range(m - 1, -1, -1):
            mejor = abajo[j] if abajo[j] > fila[j + 1] else fila[j + 1]
            if abajo[j + 1] >= mejor and igual(x, b[j]):
                mejor = abajo[j + 1] + 1
            fila[j] = mejor
    out, i, j = [], 0, 0
    while i < n and j < m:
        if largo[i][j] == largo[i + 1][j + 1] + 1 and igual(a[i], b[j]):
            out.append((i, j))
            i, j = i + 1, j + 1
        elif largo[i + 1][j] >= largo[i][j + 1]:
            i += 1
        else:
            j += 1
    return out


def emparejar(lineas: list[tuple[float, str]], oidas: list[Oida]) -> Emparejado:
    """Busca lo que Whisper oyó DENTRO de la letra (inicio_s, texto) por el orden de las palabras, sin mirar las horas:
    así sirve también para otra edición o un cover, con los tiempos corridos. Una palabra suelta que coincide no dice
    nada (cualquier letra comparte «que» o «corazón»): solo cuentan las que tienen otra pareja al lado."""
    oidas_h = _horas_de_las_palabras(oidas)
    letra: list[tuple[int, float, str]] = []
    for k, (inicio, texto) in enumerate(lineas):
        ps = palabras(texto)
        if not ps:
            continue
        sigue = lineas[k + 1][0] if k + 1 < len(lineas) else math.inf
        dura = max(0.0, min(sigue - inicio, FIN_LINEA_MAX_S, PALABRA_S * (len(ps) + 1)))
        letra += [(k, inicio + (n + 0.5) / len(ps) * dura, p) for n, p in enumerate(ps)]
    letra = letra[:MAX_PALABRAS]
    if not oidas_h or not letra:
        return Emparejado(len(oidas_h), 0, 0.0, [])
    pares = _comun_en_orden([p for _, _, p in letra], [p for _, p in oidas_h])
    apoyados: set[int] = set()
    for x in range(len(pares) - 1):
        (i, j), (i2, j2) = pares[x], pares[x + 1]
        if i2 - i <= APOYO_HUECO and j2 - j <= APOYO_HUECO:
            apoyados |= {x, x + 1}
    anclas = [Ancla(letra[pares[x][0]][0], letra[pares[x][0]][1], oidas_h[pares[x][1]][0]) for x in sorted(apoyados)]
    return Emparejado(len(oidas_h), len(anclas), len(anclas) / len(oidas_h), anclas)
