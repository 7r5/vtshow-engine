"""Parte las líneas largas de la letra en pedazos cortos, uno tras otro (decisión del manager, 2026-12-22).

Cada pedazo es una línea normal, con su inicio y su fin: la página no cambia. Se corta en la puntuación, donde la voz
hace una pausa o antes de una palabra que abre frase («y», «que», «pero»…), sin dejar una palabra sola y en pedazos
parejos. Con la hora de cada palabra (`palabras`: [[posición en el texto, inicio, fin], …]) cada pedazo empieza cuando
se canta; sin ellas, el tiempo de la línea se reparte por letras.
"""
from __future__ import annotations

import math

MAX_PEDAZO = 44             # letras: la línea y «la que sigue» se ven enteras en la caja de la escena de canto
ABREN_FRASE = frozenset("y e o ni que pero porque cuando como donde si aunque mientras hasta para por con sin".split())
NO_CIERRAN = frozenset("y e o ni que de del a al en con por para sin el la los las un una mi tu su".split())
PUNTUACION = ",.;:!?…"
SEPARACION_S = 0.3          # dos pedazos no empiezan más juntos que esto
PAUSA_S = 0.6               # un silencio así entre dos palabras es buen sitio para cortar


def _suelta(palabra: str) -> str:
    return palabra.strip(PUNTUACION + "¡¿\"'()«»-—").casefold()


def cortar(texto: str, max_car: int = MAX_PEDAZO, pausas: frozenset = frozenset()) -> list[str]:
    """El texto en pedazos de a lo más `max_car` letras (salvo una palabra que sola mida más). `pausas`: antes de qué
    palabras (contadas desde 0) la voz se detiene."""
    ps = texto.split()
    entero = " ".join(ps)
    if len(entero) <= max_car or len(ps) < 2:
        return [entero] if entero else []
    meta = len(entero) / math.ceil(len(entero) / max_car)
    mejor: list[tuple[float, int]] = [(0.0, 0)] + [(math.inf, 0)] * len(ps)       # (costo, dónde empezó el último)
    for j in range(1, len(ps) + 1):
        largo = -1
        for i in range(j - 1, -1, -1):
            largo += len(ps[i]) + 1
            if largo > max_car and j - i > 1:
                break
            costo = mejor[i][0] + 100 + (largo - meta) ** 2 / 20          # pocos pedazos y parejos
            if j - i == 1:
                costo += 1000                                               # una palabra sola, solo si no hay de otra
            if j < len(ps) and j not in pausas and not ps[j - 1].endswith(tuple(PUNTUACION)):
                costo += 30 if _suelta(ps[j]) in ABREN_FRASE else 60
                if _suelta(ps[j - 1]) in NO_CIERRAN:
                    costo += 40
            if costo < mejor[j][0]:
                mejor[j] = (costo, i)
    pedazos, j = [], len(ps)
    while j:
        i = mejor[j][1]
        pedazos.append(" ".join(ps[i:j]))
        j = i
    return pedazos[::-1]


def partir(texto: str, inicio: float, fin: float, palabras: list | None = None, max_car: int = MAX_PEDAZO) -> list[dict]:
    """[{"inicio", "fin", "texto"}] para una línea: ella misma si cabe."""
    marcas = {p: (i, f) for p, i, f in palabras or []}
    pausas, posicion, anterior = set(), 0, None
    for n, palabra in enumerate(texto.split()):
        marca = marcas.get(posicion)
        if marca and anterior is not None and marca[0] - anterior >= PAUSA_S:
            pausas.add(n)
        anterior = marca[1] if marca else None
        posicion += len(palabra) + 1
    pedazos = cortar(texto, max_car, frozenset(pausas))
    if len(pedazos) < 2:
        return [{"inicio": inicio, "fin": fin, "texto": texto}]
    entero = " ".join(pedazos)
    inicios, posicion = [inicio], 0
    for k, pedazo in enumerate(pedazos[:-1], 1):
        posicion += len(pedazo) + 1
        suya = [i for p, i, _ in (palabras or []) if p <= posicion]
        t = suya[-1] if suya else inicio + (fin - inicio) * posicion / len(entero)
        # en orden y dentro de la línea, con sitio para los que faltan
        resto = len(pedazos) - k
        tope = fin - resto * min(SEPARACION_S, (fin - inicio) / len(pedazos))
        piso = inicios[-1] + min(SEPARACION_S, (fin - inicio) / len(pedazos))
        inicios.append(round(min(max(t, piso), tope), 3))
    finales = inicios[1:] + [fin]
    return [{"inicio": a, "fin": b, "texto": p} for a, b, p in zip(inicios, finales, pedazos)]


def _hora(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def en_pedazos(crudo):
    """La letra de la cocina (`{"lineas": [...]}` o la lista) con sus líneas largas partidas. Lo que no tenga la forma
    esperada pasa tal cual: quien la convierte (`letra.a_milisegundos`) ya sabe decir qué le falta."""
    lineas = crudo.get("lineas") if isinstance(crudo, dict) else crudo
    if not isinstance(lineas, list):
        return crudo
    salida: list = []
    for x in lineas:
        if isinstance(x, dict) and isinstance(x.get("texto"), str) and _hora(x.get("inicio")) and _hora(x.get("fin")) \
                and x["fin"] > x["inicio"]:
            salida += partir(x["texto"], x["inicio"], x["fin"], x.get("palabras"))
        else:
            salida.append(x)
    return {**crudo, "lineas": salida} if isinstance(crudo, dict) else salida
