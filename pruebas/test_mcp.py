"""Servidor MCP: una capa delgada sobre la API, con los mismos tokens y alcances.

La API es la única que autoriza: el MCP solo reenvía el token del cliente. Estas
pruebas revisan que no haya una ruta de Muse sin herramienta, que un token sin
alcance choque contra la API (no contra una copia de los permisos), que el riesgo
alto siga esperando confirmación, y que el cliente oficial de MCP se entienda con
el servidor por HTTP real, en el protocolo nuevo y en el anterior.
"""
import asyncio
import inspect
import json
import re
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from vtshow.api.app import crear_app
from vtshow.api.auth import Tokens
from vtshow.mcp.servidor import HERRAMIENTAS, RUTA_MCP, crear_app_mcp
from vtshow.nucleo import comandos

from conftest import en_vivo
from vtshow.reloj import HORA

ACEPTA = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
VERSION_ANTERIOR = "2025-06-18"


@pytest.fixture
def tokens():
    tokens = Tokens()
    t = {c: tokens.nuevo(c, ["pixela"]) for c in ["conductor", "ingesta", "cerebro", "cocina", "muse", "panel"]}
    t["muse_otra"] = tokens.nuevo("muse", ["otra"])
    t["muse_todos"] = tokens.nuevo("muse", ["*"])
    return tokens, t


@pytest.fixture
def api_app(nucleo, tokens):
    return crear_app(nucleo, tokens[0], programar_cada_s=None)


@pytest.fixture
def mcp(api_app, tokens):
    app = crear_app_mcp("http://nucleo", transporte=httpx.ASGITransport(app=api_app))
    with TestClient(app) as cliente:
        yield cliente, tokens[1]


class Sesion:
    """Un cliente MCP mínimo sobre HTTP, como lo haría un cliente de 2025 (con initialize)."""

    def __init__(self, cliente, token):
        self.cliente, self.token, self.n = cliente, token, 0

    def rpc(self, metodo, params=None, version=VERSION_ANTERIOR):
        self.n += 1
        cabeceras = {**ACEPTA, "Authorization": f"Bearer {self.token}"}
        if version:
            cabeceras["MCP-Protocol-Version"] = version
        cuerpo = {"jsonrpc": "2.0", "id": self.n, "method": metodo}
        if params is not None:
            cuerpo["params"] = params
        r = self.cliente.post(RUTA_MCP, json=cuerpo, headers=cabeceras)
        assert r.status_code == 200, r.text
        return r.json()

    def iniciar(self):
        r = self.rpc("initialize", {"protocolVersion": VERSION_ANTERIOR, "capabilities": {},
                                    "clientInfo": {"name": "prueba", "version": "1"}}, version=None)
        return r["result"]

    def herramientas(self):
        return {t["name"]: t for t in self.rpc("tools/list")["result"]["tools"]}

    def llamar(self, nombre, **args):
        res = self.rpc("tools/call", {"name": nombre, "arguments": args})["result"]
        return res["isError"], json.loads(res["content"][0]["text"])


# ── autenticación ────────────────────────────────────────────────

def test_sin_token_o_con_token_falso_responde_401_con_www_authenticate(mcp):
    cliente, _ = mcp
    for cabeceras in ({}, {"Authorization": "Bearer vts_falso"}, {"Authorization": "Basic abc"}):
        r = cliente.post(RUTA_MCP, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                         headers={**ACEPTA, **cabeceras})
        assert r.status_code == 401
        assert r.json()["codigo"] == "token_invalido"
        assert r.headers["www-authenticate"].startswith("Bearer")


def test_salud_sin_token_y_nada_fuera_de_mcp(mcp):
    cliente, t = mcp
    assert cliente.get("/salud").json()["ok"] is True
    assert cliente.get("/v1/personajes/pixela/fila", headers={"Authorization": f"Bearer {t['muse']}"}).status_code == 404


def test_si_la_api_no_responde_es_503_no_401(tokens):
    app = crear_app_mcp("http://127.0.0.1:9")   # nadie escucha ahí
    with TestClient(app) as cliente:
        r = cliente.post(RUTA_MCP, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                         headers={**ACEPTA, "Authorization": f"Bearer {tokens[1]['muse']}"})
    assert r.status_code == 503 and r.json()["codigo"] == "api_no_disponible"


def test_initialize_trae_las_instrucciones_del_riesgo_alto(mcp):
    cliente, t = mcp
    res = Sesion(cliente, t["muse"]).iniciar()
    assert res["protocolVersion"] == VERSION_ANTERIOR
    assert res["serverInfo"]["name"] == "vtshow"
    assert "confirmar_comando" in res["instructions"] and "explícita" in res["instructions"]


@pytest.mark.parametrize("version", ["2025-11-25", "2025-06-18", "2025-03-26"])
@pytest.mark.parametrize("ruta", [RUTA_MCP, RUTA_MCP + "/"])
def test_las_versiones_que_negocia_muse_sin_redirecciones(mcp, version, ruta):
    """Muse negocia estas tres y no sigue redirecciones: cada paso responde 200 directo."""
    cliente, t = mcp
    cab = {**ACEPTA, "Authorization": f"Bearer {t['muse']}"}
    r = cliente.post(ruta, follow_redirects=False, headers=cab, json={
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "muse", "version": "1"}}})
    assert r.status_code == 200 and r.json()["result"]["protocolVersion"] == version
    r = cliente.post(ruta, follow_redirects=False, headers={**cab, "MCP-Protocol-Version": version},
                     json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert r.status_code == 200 and {h["name"] for h in r.json()["result"]["tools"]} == set(HERRAMIENTAS)


# ── mismos alcances que la API ───────────────────────────────────

def test_muse_ve_todas_las_herramientas_y_otros_clientes_ninguna(mcp):
    cliente, t = mcp
    assert set(Sesion(cliente, t["muse"]).herramientas()) == set(HERRAMIENTAS)
    assert set(Sesion(cliente, t["panel"]).herramientas()) == set(HERRAMIENTAS)
    for otro in ("conductor", "ingesta", "cerebro", "cocina"):
        assert Sesion(cliente, t[otro]).herramientas() == {}


def _argumentos_minimos(h):
    esquema = h.esquema()
    args = {}
    for nombre in esquema["required"]:
        prop = esquema["properties"][nombre]
        if "enum" in prop:
            args[nombre] = prop["enum"][0]
        elif prop.get("type") == "integer":
            args[nombre] = 1
        else:
            args[nombre] = "x"
    return args


@pytest.mark.parametrize("nombre", sorted(HERRAMIENTAS))
def test_un_token_sin_alcance_lo_detiene_la_api_no_el_mcp(mcp, nombre):
    """El MCP no tiene su propia lista de permisos: la llamada llega a la API y la API dice que no."""
    cliente, t = mcp
    h = HERRAMIENTAS[nombre]
    error, cuerpo = Sesion(cliente, t["conductor"]).llamar(nombre, personaje="pixela", **_argumentos_minimos(h))
    if nombre == "ver_autonomia":
        # La excepción con nombre propio (review del PR #103): el token del Conductor trae el
        # alcance de solo lectura `autonomia` porque es el que el relé del pod usa para preguntar
        # si puede salir a Twitch. Leer esto sí puede; todo lo demás sigue detenido por la API.
        assert not error
    else:
        assert error and cuerpo["codigo"] == "sin_permiso" and cuerpo["estado_http"] == 403
    error, cuerpo = Sesion(cliente, t["muse_otra"]).llamar(nombre, personaje="pixela", **_argumentos_minimos(h))
    assert error and cuerpo["codigo"] == "sin_permiso"


def _rutas_de_personaje(api_app):
    for ruta in api_app.routes:
        camino = getattr(ruta, "path", "")
        if camino.startswith("/v1/personajes/{slug}/"):
            for metodo in sorted(ruta.methods - {"HEAD"}):
                yield metodo, camino.removeprefix("/v1/personajes/{slug}/")


def test_cada_ruta_que_muse_alcanza_tiene_su_herramienta_y_ninguna_mas(api_app, tokens):
    """Si alguien agrega una ruta para Muse en la API y no aquí (o al revés), esta prueba lo detecta."""
    t = tokens[1]
    cliente = TestClient(api_app)
    alcanzables = set()
    for metodo, ruta in _rutas_de_personaje(api_app):
        url = "/v1/personajes/pixela/" + re.sub(r"\{\w+\}", "1", ruta)
        # Un cuerpo que pase la validación de `latido`, que revisa el permiso adentro.
        r = cliente.request(metodo, url, json={"componente": "ingesta"},
                            headers={"Authorization": f"Bearer {t['muse']}"})
        if r.status_code != 403:
            alcanzables.add((metodo, ruta))
    del_mcp = {(h.metodo, h.ruta) for h in HERRAMIENTAS.values()}
    assert alcanzables == del_mcp


def test_el_alcance_declarado_de_cada_herramienta_es_el_de_la_api(api_app, tokens):
    """El alcance solo sirve para listar, pero no debe mentir: un token con solo ese alcance pasa."""
    clientes = TestClient(api_app)
    for h in HERRAMIENTAS.values():
        tk = Tokens()
        token = tk.nuevo("muse", ["pixela"])
        tk.entradas[-1]["alcances"] = [h.alcance]
        token_sin = tk.nuevo("muse", ["pixela"])
        tk.entradas[-1]["alcances"] = sorted({"comandos", "comunidad", "observar"} - {h.alcance})
        app = crear_app(api_app.state.nucleo, tk, programar_cada_s=None)
        c = TestClient(app)
        url = "/v1/personajes/pixela/" + re.sub(r"\{\w+\}", "1", h.ruta)
        con = c.request(h.metodo, url, json={}, headers={"Authorization": f"Bearer {token}"})
        sin = c.request(h.metodo, url, json={}, headers={"Authorization": f"Bearer {token_sin}"})
        assert con.status_code != 403, h.nombre
        assert sin.status_code == 403, h.nombre
    del clientes


# ── comandos ─────────────────────────────────────────────────────

def test_riesgo_alto_espera_confirmacion_y_solo_confirmar_lo_ejecuta(mcp, p, reloj):
    cliente, t = mcp
    en_vivo(p, reloj)
    s = Sesion(cliente, t["muse"])
    error, cmd = s.llamar("comando", comando="autorizar_autonomia", texto_original="autoriza 7 días")
    assert not error and cmd["estado"] == "esperando_confirmacion" and cmd["riesgo"] == "alto"
    hasta = reloj.ahora() + HORA
    assert not p.app.anfitrion.autorizacion_vigente("pixela", reloj.ahora(), hasta)   # nada se autorizó todavía
    error, visto = s.llamar("ver_comando", comando_id=cmd["id"])
    assert visto["estado"] == "esperando_confirmacion"
    error, hecho = s.llamar("confirmar_comando", comando_id=cmd["id"])
    assert not error and hecho["estado"] == "hecho"
    assert p.app.anfitrion.autorizacion_vigente("pixela", reloj.ahora(), hasta)


def test_confirmar_es_herramienta_destructiva_y_ver_es_de_solo_lectura(mcp):
    cliente, t = mcp
    hs = Sesion(cliente, t["muse"]).herramientas()
    assert hs["confirmar_comando"]["annotations"]["destructiveHint"] is True
    assert hs["ver_fila"]["annotations"]["readOnlyHint"] is True
    assert hs["comando"]["inputSchema"]["properties"]["comando"]["enum"] == list(comandos.CATALOGO)
    assert "clave" not in hs["comando"]["inputSchema"]["required"]
    assert "cortar_stream (alto)" in hs["comando"]["description"]


def test_la_misma_clave_no_ejecuta_dos_veces(mcp, p, reloj):
    cliente, t = mcp
    en_vivo(p, reloj)
    s = Sesion(cliente, t["muse"])
    _, a = s.llamar("comando", comando="decir", args={"texto": "ya casi empezamos"}, clave="k1")
    _, b = s.llamar("comando", comando="decir", args={"texto": "ya casi empezamos"}, clave="k1")
    assert a["id"] == b["id"]
    assert p.db.valor("SELECT COUNT(*) FROM tareas WHERE origen = 'manager'") == 1


def test_sin_clave_cada_llamada_es_un_comando_nuevo(mcp, p, reloj):
    cliente, t = mcp
    en_vivo(p, reloj)
    s = Sesion(cliente, t["muse"])
    _, a = s.llamar("comando", comando="estado")
    _, b = s.llamar("comando", comando="estado")
    assert a["id"] != b["id"] and a["clave_idempotencia"].startswith("mcp-")


def test_la_regla_rota_llega_con_su_nombre(mcp):
    cliente, t = mcp
    s = Sesion(cliente, t["muse"])
    error, cuerpo = s.llamar("comando", comando="no_existe")
    assert error and cuerpo["codigo"] == "comando_desconocido" and cuerpo["estado_http"] == 422
    error, cuerpo = s.llamar("registrar_interaccion", red="x", id_plataforma="1", mensaje_id="m", tipo="telepatia")
    assert error and cuerpo["codigo"] == "argumento_invalido" and "telepatia" in cuerpo["detalle"]
    error, cuerpo = s.llamar("ver_comando", comando_id=999)
    assert error and cuerpo["codigo"] == "comando" and cuerpo["estado_http"] == 404


def test_personaje_por_defecto_solo_si_el_token_es_de_uno(mcp):
    cliente, t = mcp
    error, _ = Sesion(cliente, t["muse"]).llamar("ver_alarmas")
    assert not error
    error, cuerpo = Sesion(cliente, t["muse_todos"]).llamar("ver_alarmas")
    assert error and cuerpo["codigo"] == "falta_personaje"
    error, _ = Sesion(cliente, t["muse_todos"]).llamar("ver_alarmas", personaje="pixela")
    assert not error


def test_un_dm_registrado_por_mcp_queda_privado(mcp, p, reloj):
    cliente, t = mcp
    en_vivo(p, reloj)
    error, r = Sesion(cliente, t["muse"]).llamar(
        "registrar_interaccion", red="instagram", id_plataforma="ig-1", usuario="pedrito", mensaje_id="dm-1",
        tipo="dm", texto="algo privado")
    assert not error
    fila = p.db.uno("SELECT visibilidad FROM interacciones WHERE id = ?", (r["interaccion_id"],))
    assert fila["visibilidad"] != "publica"


# ── el catálogo que ve Muse coincide con el código ───────────────

def _args_que_lee(fn, vistos=None) -> set[str]:
    vistos = vistos or set()
    if fn in vistos:
        return set()
    vistos.add(fn)
    fuente = inspect.getsource(fn)
    leidos = set(re.findall(r'(?:_texto|_entero)\(\s*args,\s*"(\w+)"', fuente))
    leidos |= set(re.findall(r'args(?:\.get\(|\[)"(\w+)"', fuente))
    if re.search(r"_texto\(args\)", fuente):
        leidos.add("texto")
    for llamada in re.findall(r"\b(_\w+)\(p, args\)", fuente):
        leidos |= _args_que_lee(getattr(comandos, llamada), vistos)
    return leidos


@pytest.mark.parametrize("nombre", sorted(comandos.CATALOGO))
def test_los_argumentos_documentados_son_los_que_lee_el_codigo(nombre):
    assert set(comandos.ARGUMENTOS[nombre]) == _args_que_lee(comandos.CATALOGO[nombre].manejador)


def test_ningun_comando_sin_argumentos_documentados():
    assert set(comandos.ARGUMENTOS) == set(comandos.CATALOGO)


# ── de punta a punta, con el cliente oficial y HTTP real ─────────

def _puerto_libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Servidor:
    def __init__(self, app):
        self.puerto = _puerto_libre()
        self.uv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.puerto, log_level="warning"))
        self.hilo = threading.Thread(target=self.uv.run, daemon=True)

    def __enter__(self):
        self.hilo.start()
        limite = time.monotonic() + 10
        while not self.uv.started:
            assert time.monotonic() < limite, "el servidor no arrancó"
            time.sleep(0.02)
        return f"http://127.0.0.1:{self.puerto}"

    def __exit__(self, *exc):
        self.uv.should_exit = True
        self.hilo.join(5)


@pytest.mark.parametrize("modo", ["auto", "legacy"])
def test_cliente_oficial_de_punta_a_punta(api_app, tokens, p, reloj, modo):
    import httpx2
    from mcp.client import Client
    from mcp.client.streamable_http import streamable_http_client

    en_vivo(p, reloj)
    t = tokens[1]
    with _Servidor(api_app) as url_api, _Servidor(crear_app_mcp(url_api)) as url_mcp:
        async def correr():
            http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {t['muse']}"}, timeout=30)
            async with http, Client(streamable_http_client(url_mcp + RUTA_MCP, http_client=http), mode=modo) as c:
                nombres = {h.name for h in (await c.list_tools()).tools}
                estado = await c.call_tool("comando", {"comando": "estado", "texto_original": "¿cómo va?"})
                alto = await c.call_tool("comando", {"comando": "cortar_stream"})
                return nombres, estado, alto

        nombres, estado, alto = asyncio.run(correr())
    assert nombres == set(HERRAMIENTAS)
    assert not estado.is_error
    assert json.loads(estado.content[0].text)["resultado"]["sesion"]["estado"] == "en_vivo"
    assert json.loads(alto.content[0].text)["estado"] == "esperando_confirmacion"
    assert p.fila.sesion_activa()["estado"] == "en_vivo"      # el stream sigue: nadie confirmó
