"""Mutaciones del ranking de fans (#40): cada regla se rompe a propósito y su
verificación tiene que fallar; si la mutación sobrevive, la prueba no cuidaba
nada. Corre aparte: `pytest -m mutacion pruebas/test_comunidad_ranking_mutaciones.py`.
Datos inventados, como en el resto de la comunidad.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from vtshow.personajes.paquete import RankingYaml

pytestmark = pytest.mark.mutacion

TZ = ZoneInfo("America/Mexico_City")
DIA1 = int(datetime(2026, 1, 5, 12, tzinfo=TZ).timestamp() * 1000)
DIA2 = int(datetime(2026, 1, 6, 12, tzinfo=TZ).timestamp() * 1000)

_contador = {"n": 0}


def _sufijo() -> str:
    _contador["n"] += 1
    return str(_contador["n"])


def detecta(parche, verificacion, p):
    """La verificación pasa sola, y con la regla rota (el parche) falla."""
    verificacion(p)
    with pytest.MonkeyPatch.context() as mp:
        parche(mp)
        with pytest.raises((AssertionError, pytest.fail.Exception)):
            verificacion(p)


def _verificar_ejemplo(p):
    """El ejemplo numérico del issue: 65 puntos, nivel A (ver test_comunidad_ranking).
    Datos frescos por corrida (sufijo único): la limpia y la rota comparten la
    misma base del fixture, como en las demás mutaciones de la comunidad."""
    s = _sufijo()
    pid = p.comunidad.crear_persona(f"Fan Mutante {s}")
    iid, _ = p.comunidad.identidad("instagram", f"id-mutante-{s}", f"fanmutante{s}", persona_id=pid)
    datos = [
        (f"mut{s}-1", DIA1, "comentario", "https://ejemplo.test/p/1", "positivo"),
        (f"mut{s}-2", DIA1, "comentario", "https://ejemplo.test/p/2", None),
        (f"mut{s}-3", DIA2, "comentario", "https://ejemplo.test/p/1", None),
        (f"mut{s}-4", DIA2, "respuesta_hilo", None, "vulgar"),
    ]
    for mensaje_id, cuando, tipo, url, clasificacion in datos:
        p.comunidad.registrar_interaccion(
            identidad_id=iid, red="instagram", mensaje_id=mensaje_id, tipo=tipo,
            texto="mensaje de ejemplo", registrada_por="muse", ocurrio_en=cuando,
            url=url, clasificacion=clasificacion)
    p.comunidad.recalcular_ranking(p.paquete.comunidad.ranking)
    fila = p.db.uno("SELECT puntos, nivel FROM ranking WHERE persona_id = ?", (pid,))
    assert (fila["puntos"], fila["nivel"]) == (65, "A")


def test_se_nota_si_la_formula_devuelve_cero(p):
    detecta(lambda mp: mp.setattr(RankingYaml, "calcular", lambda self, **kw: 0),
            _verificar_ejemplo, p)


def test_se_nota_si_el_nivel_siempre_es_el_fondo(p):
    detecta(lambda mp: mp.setattr(RankingYaml, "nivel_para", lambda self, puntos: "D"),
            _verificar_ejemplo, p)
