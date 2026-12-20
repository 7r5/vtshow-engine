"""Las tres mutaciones de #97 para el importador de comunidad.

Cada regla se rompe a propósito y su verificación tiene que fallar; si la
mutación sobrevive, la prueba no cuidaba nada. Corre aparte:
`pytest -m mutacion pruebas/test_comunidad_importar_mutaciones.py`.
Cada verificación usa datos frescos (sufijo único por corrida), porque la
limpia y la rota comparten la misma base del fixture.
"""
from __future__ import annotations

import contextlib

import pytest

from vtshow.nucleo import importar_fans

pytestmark = pytest.mark.mutacion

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


# ── lista blanca de fuentes públicas ──────────────────────────────

def _verificar_lista_blanca(p):
    s = _sufijo()
    datos = {
        "people": [{"key": f"k{s}", "username": f"u{s}", "name": "U",
                    "platform_ids": {"instagram": f"id{s}"}, "role": "fan",
                    "tags": [], "temas": []}],
        "interactions": [{"id": f"dm{s}", "author_username": f"u{s}", "author_id": f"id{s}",
                          "created_at": "2026-01-01T10:00:00Z", "platform": "instagram",
                          "source": "dm", "text": "secreto", "temas": []}],
        "identidades_entre_redes": {},
    }
    r = importar_fans.importar(p, datos, fuente="fans.json")
    assert r["guardadas"] == 0 and r["no_publicas_descartadas"] == 1
    assert p.db.valor("SELECT COUNT(*) FROM interacciones WHERE mensaje_id = ?", (f"dm{s}",)) == 0


def test_se_nota_que_dm_entre_en_la_lista_blanca(p):
    detecta(lambda mp: mp.setitem(importar_fans._FUENTES_PUBLICAS, "dm", "comentario"),
            _verificar_lista_blanca, p)


# ── búsqueda por username dentro de la misma red ──────────────────

def _verificar_busqueda_por_red(p):
    s = _sufijo()
    datos = {
        "people": [
            {"key": f"ig{s}", "username": f"mismo{s}", "name": "IG",
             "platform_ids": {"instagram": f"a{s}"}, "role": "fan", "tags": [], "temas": []},
            {"key": f"yt{s}", "username": f"mismo{s}", "name": "YT",
             "platform_ids": {"youtube": f"b{s}"}, "role": "fan", "tags": [], "temas": []},
        ],
        "interactions": [
            {"id": f"mi{s}", "author_username": f"mismo{s}",
             "created_at": "2026-01-01T10:00:00Z", "platform": "instagram",
             "source": "comentario", "text": "ig", "temas": []},
            {"id": f"my{s}", "author_username": f"mismo{s}",
             "created_at": "2026-01-01T11:00:00Z", "platform": "youtube",
             "source": "comentario", "text": "yt", "temas": []},
        ],
        "identidades_entre_redes": {},
    }
    importar_fans.importar(p, datos, fuente="fans.json")
    for mensaje, red in ((f"mi{s}", "instagram"), (f"my{s}", "youtube")):
        fila_red = p.db.valor(
            "SELECT i.red FROM interacciones x JOIN identidades i ON i.id = x.identidad_id "
            "WHERE x.mensaje_id = ?", (mensaje,))
        assert fila_red == red


def test_se_nota_que_la_busqueda_por_username_cruce_redes(p):
    # Sin clave de red (todas «otra»), el username de YouTube cae en Instagram.
    detecta(lambda mp: mp.setattr(importar_fans, "_clave_red", lambda plataforma: "otra"),
            _verificar_busqueda_por_red, p)


# ── una sola transacción: todo o nada ─────────────────────────────

def _verificar_transaccion(p):
    s = _sufijo()
    datos = {
        "people": [{"key": f"t{s}", "username": f"t{s}", "name": "T",
                    "platform_ids": {"instagram": f"t{s}"}, "role": "fan",
                    "tags": [], "temas": []}],
        "interactions": [
            {"id": f"t1-{s}", "author_username": f"t{s}", "author_id": f"t{s}",
             "created_at": "2026-01-01T10:00:00Z", "platform": "instagram",
             "source": "comentario", "text": "uno", "temas": []},
            {"id": f"t2-{s}", "author_username": f"t{s}", "author_id": f"t{s}",
             "created_at": "2026-01-01T11:00:00Z", "platform": "instagram",
             "source": "comentario", "text": "dos", "temas": []},
        ],
        "identidades_entre_redes": {},
    }
    original = p.comunidad.registrar_interaccion
    llamadas = {"n": 0}

    def falla_a_la_segunda(**kw):
        llamadas["n"] += 1
        if llamadas["n"] == 2:
            raise RuntimeError("fallo simulado a media importación")
        return original(**kw)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(p.comunidad, "registrar_interaccion", falla_a_la_segunda)
        with pytest.raises(RuntimeError):
            importar_fans.importar(p, datos, fuente="fans.json")
    assert p.db.valor("SELECT COUNT(*) FROM personas WHERE nombre_publico = 'T'") == 0
    assert p.db.valor("SELECT COUNT(*) FROM interacciones WHERE mensaje_id IN (?, ?)",
                      (f"t1-{s}", f"t2-{s}")) == 0


def test_se_nota_que_la_importacion_no_sea_atomica(p):
    # Sin transacción (tx = no hacer nada), el fallo a media importación deja restos.
    detecta(lambda mp: mp.setattr(p.db, "tx", lambda: contextlib.nullcontext()),
            _verificar_transaccion, p)
