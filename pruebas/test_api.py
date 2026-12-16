"""API: tokens con alcance, 409 con el nombre de la regla, long-poll."""
import threading
import time

import pytest
import yaml
from fastapi.testclient import TestClient

from vtshow.api.app import crear_app
from vtshow.api.auth import Tokens
from vtshow.nucleo.app import Nucleo
from vtshow.reloj import RelojReal

from conftest import en_vivo


@pytest.fixture
def api(nucleo):
    tokens = Tokens()
    t = {c: tokens.nuevo(c, ["pixela"]) for c in ["conductor", "ingesta", "cerebro", "cocina", "muse", "panel"]}
    t["muse_otra"] = tokens.nuevo("muse", ["otra"])
    cliente = TestClient(crear_app(nucleo, tokens, programar_cada_s=None))
    return cliente, t


def h(token):
    return {"Authorization": f"Bearer {token}"}


def test_salud_sin_token(api):
    cliente, _ = api
    assert cliente.get("/v1/salud").json()["ok"] is True


def test_sin_token_401_y_alcance_ajeno_403(api):
    cliente, t = api
    assert cliente.get("/v1/personajes/pixela/fila").status_code == 401
    assert cliente.get("/v1/personajes/pixela/fila", headers=h(t["ingesta"])).status_code == 403
    assert cliente.get("/v1/personajes/pixela/fila", headers=h(t["muse_otra"])).status_code == 403
    assert cliente.get("/v1/personajes/pixela/fila", headers=h(t["muse"])).status_code == 200


def test_el_cerebro_no_puede_tocar_la_fila_ni_la_comunidad(api):
    cliente, t = api
    assert cliente.post("/v1/personajes/pixela/fila/tomar", json={"dueno": "x"}, headers=h(t["cerebro"])).status_code == 403
    assert cliente.get("/v1/personajes/pixela/personas", headers=h(t["cerebro"])).status_code == 403


def test_invariante_rota_responde_409_con_su_nombre(api, p, reloj):
    cliente, t = api
    en_vivo(p, reloj)
    p.fila.encolar(tipo="linea", prioridad=5, origen="cerebro", clave="a", texto="hola")
    tarea = cliente.post("/v1/personajes/pixela/fila/tomar", json={"dueno": "pod-1"}, headers=h(t["conductor"])).json()
    r = cliente.post(f"/v1/personajes/pixela/tareas/{tarea['id']}/terminar", json={"dueno": "pod-2"},
                     headers=h(t["conductor"]))
    assert r.status_code == 409 and r.json()["codigo"] == "tarea_ajena"


def test_eventos_idempotentes_por_api(api, p, reloj):
    cliente, t = api
    en_vivo(p, reloj)
    ev = {"red": "twitch", "tipo": "chat", "mensaje_id": "m1", "usuario_id": "tw-1", "usuario": "ana", "texto": "hola"}
    a = cliente.post("/v1/personajes/pixela/eventos", json=ev, headers=h(t["ingesta"])).json()
    b = cliente.post("/v1/personajes/pixela/eventos", json=ev, headers=h(t["ingesta"])).json()
    assert a["resultado"] == "registrado" and b["resultado"] == "duplicado"
    assert p.db.valor("SELECT COUNT(*) FROM interacciones") == 1


def test_muse_registra_un_dm_y_nunca_llega_al_contexto(api, p, reloj):
    cliente, t = api
    en_vivo(p, reloj)
    r = cliente.post("/v1/personajes/pixela/interacciones", headers=h(t["muse"]), json={
        "red": "instagram", "id_plataforma": "ig-1", "usuario": "ana", "mensaje_id": "dm-1", "tipo": "dm",
        "texto": "algo privado CANARIO-api"}).json()
    assert r["nueva"]
    ctx = cliente.get("/v1/personajes/pixela/contexto", headers=h(t["cerebro"])).text
    assert "CANARIO-api" not in ctx


def test_comando_de_alto_riesgo_por_api(api, p, reloj):
    cliente, t = api
    en_vivo(p, reloj)
    r = cliente.post("/v1/personajes/pixela/comandos", headers=h(t["muse"]),
                     json={"clave": "k1", "comando": "cortar_stream", "texto_original": "córtale"}).json()
    assert r["estado"] == "esperando_confirmacion"
    r = cliente.post(f"/v1/personajes/pixela/comandos/{r['id']}/confirmar", headers=h(t["muse"])).json()
    assert r["estado"] == "hecho" and p.fila.sesion_activa()["estado"] == "cierre"


def test_el_archivo_de_tokens_solo_guarda_hashes(tmp_path):
    tokens = Tokens()
    token = tokens.nuevo("muse", ["pixela"])
    ruta = tmp_path / "tokens.yaml"
    tokens.guardar(ruta)
    assert token not in ruta.read_text()
    assert Tokens.desde_archivo(ruta).verificar(token).cliente == "muse"
    assert Tokens.desde_archivo(ruta).verificar(token + "x") is None


def test_long_poll_toma_en_menos_de_2_segundos(datos, personajes_dir):
    n = Nucleo(datos=datos, personajes_dir=personajes_dir, reloj=RelojReal())
    p = n.alta_personaje("pixela")
    tokens = Tokens()
    token = tokens.nuevo("conductor", ["pixela"])
    cliente = TestClient(crear_app(n, tokens, programar_cada_s=None))
    en_vivo(p, n.reloj)
    resultado = {}

    def esperar():
        inicio = time.monotonic()
        r = cliente.post("/v1/personajes/pixela/fila/tomar", json={"dueno": "pod", "espera_ms": 10_000},
                         headers=h(token))
        resultado.update(r=r.json(), s=time.monotonic() - inicio)

    hilo = threading.Thread(target=esperar)
    hilo.start()
    time.sleep(0.3)
    p.fila.encolar(tipo="alerta", prioridad=0, origen="alerta", clave="sub-1", texto="¡Gracias por la sub!")
    hilo.join(10)
    assert resultado["r"]["clave_idempotencia"] == "sub-1"
    assert resultado["s"] < 2
