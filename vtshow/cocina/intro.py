"""¿La fuente trae al principio algo que no es la canción? (#173)

El caso: se cocinó el video musical de una canción, que abre con un diálogo. La transcripción lo metió a la letra, el
arranque quedó trabado y la letra de internet ni se probó (la mezcla no duraba como la grabación). El manager la borró.

Solo se sospecha cuando la mezcla dura bastante MÁS que las grabaciones conocidas, y aun así hace falta una prueba de
lo que Whisper oyó: que la letra empiece a oírse tarde, o que al principio se diga algo que no está en ella. Sin letra
con qué comparar, o si Whisper no oyó lo suficiente, no se juzga: un falso rechazo cuesta otra media hora de cocina.
"""
from __future__ import annotations

from . import letra_oida
from .letra_internet import Referencia

SOBRA_MIN_S = 15.0          # hasta aquí la alineación de la letra todavía puede absorberlo (letra_internet.MAX_DESFASE_S)
MAX_LETRAS = 5              # con estas versiones se compara
HABLA_MIN_PALABRAS = 8
HABLA_EN_LETRA_MIN = 0.35   # menos de esto de lo dicho al principio está en la letra: es otra cosa


def sobra_al_principio(referencia: Referencia, duracion_s: float, oidas: list[letra_oida.Oida]) -> str | None:
    """Por qué se rechaza la fuente; None si se da por buena o no hay con qué juzgarla."""
    sobra = duracion_s - referencia.tipica_s
    letras = [[(e.inicio_s, e.texto) for e in x.entradas if e.texto] for x in referencia.letras[:MAX_LETRAS]]
    if sobra <= SOBRA_MIN_S or not letras:
        return None
    tarde = []
    for lineas in letras:
        desfase = letra_oida.mejor_desfase(lineas, oidas, -letra_oida.ALCANCE_S, sobra + letra_oida.ALCANCE_S)
        if desfase is not None and desfase <= SOBRA_MIN_S:
            return None                     # así como está, cuadra con una versión conocida
        if desfase is not None:
            tarde.append(desfase)
    if tarde:
        return f"la letra empieza a oírse {min(tarde):.0f} s más tarde que en la canción"
    dichas, en_letra = letra_oida.fraccion_en_la_letra([x for lineas in letras for x in lineas], oidas, sobra)
    if dichas >= HABLA_MIN_PALABRAS and en_letra < HABLA_EN_LETRA_MIN:
        return f"dura {sobra:.0f} s más que la canción y al principio se dice algo que no está en la letra"
    return None
