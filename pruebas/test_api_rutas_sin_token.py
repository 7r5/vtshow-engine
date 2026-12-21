"""La API no contesta nada sin token salvo su salud, y la salud no lista personajes (#131).

El puerto 8770 se publica en la red del NAS: cualquiera que llegue ahí, sin token, no debe aprender qué
personajes hay cargados ni qué rutas existen (`/docs` y `/openapi.json` las publican todas con sus parámetros).
"""
import re

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.routing import Route

from vtshow.api.app import crear_app
from vtshow.api.auth import Tokens

SIN_TOKEN_PERMITIDAS = {("GET", "/v1/salud")}


def _app(nucleo, **kw):
    return crear_app(nucleo, Tokens(), programar_cada_s=None, **kw)


def _combinaciones(app):
    """Cada (método, ruta) que la app declara, con los parámetros de ruta rellenados."""
    for ruta in app.routes:
        if not isinstance(ruta, (APIRoute, Route)):
            continue
        for metodo in sorted(ruta.methods - {"HEAD", "OPTIONS"}):
            yield metodo, ruta.path, re.sub(r"\{[^}]+\}", "x", ruta.path)


def test_sin_token_solo_la_salud_contesta_200(nucleo):
    app = _app(nucleo)
    cliente = TestClient(app)
    combinaciones = list(_combinaciones(app))
    assert len(combinaciones) > 30, "la prueba no encontró las rutas de la API"
    contestan = []
    for metodo, plantilla, ruta in combinaciones:
        r = cliente.request(metodo, ruta, json={})
        if r.status_code < 400:
            contestan.append((metodo, plantilla, r.status_code))
        else:
            assert r.status_code in (401, 404), (metodo, plantilla, r.status_code)
    assert {(m, p) for m, p, _ in contestan} == SIN_TOKEN_PERMITIDAS, contestan


def test_la_salud_no_dice_que_personajes_hay(nucleo):
    cuerpo = TestClient(_app(nucleo)).get("/v1/salud").json()
    assert cuerpo["ok"] is True and "version" in cuerpo
    assert set(cuerpo) == {"ok", "version"}, cuerpo
    assert "pixela" not in str(cuerpo)


@pytest.mark.parametrize("ruta", ["/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"])
def test_por_defecto_la_documentacion_de_la_api_no_existe(nucleo, ruta):
    assert TestClient(_app(nucleo)).get(ruta).status_code == 404


def test_con_el_interruptor_de_desarrollo_la_documentacion_responde(nucleo):
    cliente = TestClient(_app(nucleo, docs=True))
    assert cliente.get("/docs").status_code == 200
    assert cliente.get("/openapi.json").status_code == 200
    assert "/v1/salud" in cliente.get("/openapi.json").json()["paths"]


def test_el_comando_servir_lee_el_interruptor(monkeypatch, nucleo, tmp_path):
    """`vtshow servir --docs` y VTSHOW_API_DOCS=1 llegan a crear_app (uvicorn se cambia por un registro)."""
    from vtshow import cli

    visto = {}
    monkeypatch.setattr("uvicorn.run", lambda app, **kw: visto.update(docs=app.docs_url))
    monkeypatch.setattr(cli, "_nucleo", lambda args: nucleo)
    monkeypatch.setattr(cli, "_datos", lambda args: tmp_path)

    def servir(*argv, entorno=None):
        visto.clear()
        for k in ("VTSHOW_API_DOCS",):
            monkeypatch.delenv(k, raising=False)
        if entorno:
            monkeypatch.setenv("VTSHOW_API_DOCS", entorno)
        assert cli.main(["servir", "--sin-programador", *argv]) == 0
        return visto["docs"]

    assert servir() is None
    assert servir("--docs") == "/docs"
    assert servir(entorno="1") == "/docs"
    assert servir(entorno="0") is None
