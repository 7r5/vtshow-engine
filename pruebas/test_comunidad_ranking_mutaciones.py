"""Mutaciones del ranking de fans (#40): cada regla se rompe a propósito y su
verificación tiene que fallar; si la mutación sobrevive, la prueba no cuidaba
nada. Corre aparte: `pytest -m mutacion pruebas/test_comunidad_ranking_mutaciones.py`.
Datos inventados, como en el resto de la comunidad.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from vtshow.nucleo.comunidad import Comunidad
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


def detecta_con(parche, verificacion, *args):
    """Como `detecta`, para verificaciones que necesitan más que `p` (el reloj)."""
    verificacion(*args)
    with pytest.MonkeyPatch.context() as mp:
        parche(mp)
        with pytest.raises((AssertionError, pytest.fail.Exception)):
            verificacion(*args)


def _fan(p, nombre: str, red: str = "instagram"):
    pid = p.comunidad.crear_persona(nombre)
    iid, _ = p.comunidad.identidad(red, f"id-{nombre}".replace(" ", "-").lower(), nombre, persona_id=pid)
    return pid, iid


def _decir(p, iid, mensaje_id: str, red: str = "instagram"):
    p.comunidad.registrar_interaccion(
        identidad_id=iid, red=red, mensaje_id=mensaje_id, tipo="comentario", texto="mensaje de ejemplo",
        registrada_por="muse", ocurrio_en=DIA1)


def _en_el_ranking(p, pid: int) -> bool:
    return p.db.uno("SELECT 1 FROM ranking WHERE persona_id = ?", (pid,)) is not None


def _verificar_quien_queda_fuera(p):
    """Un fan entra; el manager, quien tiene la regla «no_es_fan» y quien fue olvidado, no."""
    s = _sufijo()
    fan, i_fan = _fan(p, f"Fan Dentro {s}")
    manager, i_man = _fan(p, f"Manager Fuera {s}")
    p.comunidad.poner_rol(manager, "manager")
    no_fan, i_no = _fan(p, f"No Fan Fuera {s}")
    p.comunidad.agregar_regla(no_fan, "no_es_fan")
    olvidada, i_olv = _fan(p, f"Olvidada Fuera {s}")
    for n, iid in enumerate((i_fan, i_man, i_no, i_olv)):
        _decir(p, iid, f"fuera{s}-{n}")
    p.comunidad.olvidar(olvidada)
    p.comunidad.recalcular_ranking(p.paquete.comunidad.ranking)
    assert _en_el_ranking(p, fan)
    assert not _en_el_ranking(p, manager)
    assert not _en_el_ranking(p, no_fan)
    assert not _en_el_ranking(p, olvidada)


def test_se_nota_si_la_regla_no_es_fan_deja_de_excluir(p):
    detecta(lambda mp: mp.setattr(Comunidad, "tiene_regla", lambda self, *a, **kw: False),
            _verificar_quien_queda_fuera, p)


def _olvidar_sin_marcar(original):
    """Un olvido que borra todo pero deja a la persona con un nombre cualquiera: el ranking ya no la reconoce."""
    def olvidar(self, persona_id):
        original(self, persona_id)
        self.db.ejecutar("UPDATE personas SET nombre_publico = 'alguien' WHERE id = ?", (self.canonica(persona_id),))
    return olvidar


def test_se_nota_si_una_persona_olvidada_vuelve_al_ranking(p):
    detecta(lambda mp: mp.setattr(Comunidad, "olvidar", _olvidar_sin_marcar(Comunidad.olvidar)),
            _verificar_quien_queda_fuera, p)


def _verificar_recalculo_al_cerrar(p, reloj):
    s = _sufijo()
    pid, iid = _fan(p, f"Fan Cierre {s}")
    _decir(p, iid, f"cie{s}-1")
    sid = p.abrir_sesion(turno_ref=None, inicio=reloj.ahora(), fin=reloj.ahora() + 3_600_000)
    p.poner_estado_sesion(sid, "en_vivo")
    assert not _en_el_ranking(p, pid)
    p.poner_estado_sesion(sid, "terminada")
    assert _en_el_ranking(p, pid)


def test_se_nota_si_al_cerrar_la_sesion_no_se_recalcula(p, reloj):
    detecta_con(lambda mp: mp.setattr(Comunidad, "recalcular_ranking", lambda self, cfg: 0),
                _verificar_recalculo_al_cerrar, p, reloj)


def _verificar_tipos_que_cuentan(p):
    """Solo comentario y post cuentan como comentario, y el chat con tope 3 por
    sesión (#122): 2 × 10 + 3 × 10 = 50; los demás tipos no suman ese peso."""
    s = _sufijo()
    pid, iid = _fan(p, f"Fan Tipos {s}")
    sesion = p.abrir_sesion(turno_ref=None, inicio=p.reloj.ahora(), fin=p.reloj.ahora() + 3_600_000)
    p.poner_estado_sesion(sesion, "en_vivo")
    p.poner_estado_sesion(sesion, "terminada")   # solo puede haber una sesión activa a la vez
    datos = [("comentario", None), ("post", None), ("dm", None), ("whisper", None),
             ("donacion", None), ("sub", None), ("bits", None)] + [("chat", sesion)] * 10
    for n, (tipo, sesion) in enumerate(datos):
        p.comunidad.registrar_interaccion(
            identidad_id=iid, red="instagram", mensaje_id=f"tip{s}-{n}", tipo=tipo,
            texto="mensaje de ejemplo", registrada_por="muse", ocurrio_en=DIA1,
            sesion_id=sesion)
    p.comunidad.recalcular_ranking(p.paquete.comunidad.ranking)
    fila = p.db.uno("SELECT puntos FROM ranking WHERE persona_id = ?", (pid,))
    assert fila["puntos"] == 50


def test_se_nota_si_todo_vuelve_a_contar_como_comentario(p):
    cfg = p.paquete.comunidad.ranking
    detecta(lambda mp: mp.setattr(cfg, "tipos_comentario",
                                  ["comentario", "post", "dm", "whisper", "donacion", "sub", "bits"]),
            _verificar_tipos_que_cuentan, p)


def test_se_nota_si_el_chat_pierde_el_tope(p):
    cfg = p.paquete.comunidad.ranking
    detecta(lambda mp: mp.setattr(cfg, "chat_tope_por_sesion", 10_000),
            _verificar_tipos_que_cuentan, p)
