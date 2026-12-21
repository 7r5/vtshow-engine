"""API: tokens con alcance, 409 con el nombre de la regla, long-poll."""
import threading
import time

import pytest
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


def test_revocar_quita_solo_ese_cliente_y_personaje(nucleo):
    tokens = Tokens()
    cocina = tokens.nuevo("cocina", ["pixela"])
    cocina_otra = tokens.nuevo("cocina", ["otra"])
    muse_t = tokens.nuevo("muse", ["pixela"])
    assert tokens.revocar("cocina", "pixela") == 1
    assert tokens.verificar(cocina) is None
    assert tokens.verificar(cocina_otra).cliente == "cocina"
    assert tokens.verificar(muse_t).cliente == "muse"
    assert tokens.revocar("cocina", "pixela") == 0


def test_rotar_es_revocar_primero_y_crear_despues():
    """`revocar` es por cliente y personaje, no por token: si ya existe el nuevo, también lo apaga (docs/despliegue-nas.md)."""
    tokens = Tokens()
    viejo = tokens.nuevo("cocina", ["pixela"])
    assert tokens.revocar("cocina", "pixela") == 1
    nuevo = tokens.nuevo("cocina", ["pixela"])
    assert tokens.verificar(viejo) is None and tokens.verificar(nuevo).cliente == "cocina"
    # al revés, con los dos creados, se van los dos: por eso la rotación revoca antes de crear
    tokens.nuevo("cocina", ["pixela"])
    assert tokens.revocar("cocina", "pixela") == 2 and tokens.verificar(nuevo) is None


def test_token_revocado_recibe_401_y_los_demas_siguen(nucleo, tmp_path):
    ruta = tmp_path / "tokens.yaml"
    tokens = Tokens()
    viejo = tokens.nuevo("cocina", ["pixela"])
    muse_t = tokens.nuevo("muse", ["pixela"])
    tokens.guardar(ruta)
    assert tokens.revocar("cocina", "pixela") == 1
    tokens.guardar(ruta)
    # el Núcleo relee el archivo al arrancar: con la copia nueva el viejo ya no entra
    cliente = TestClient(crear_app(nucleo, Tokens.desde_archivo(ruta), programar_cada_s=None))
    assert cliente.get("/v1/personajes/pixela/fila", headers=h(viejo)).status_code == 401
    assert cliente.get("/v1/personajes/pixela/fila", headers=h(muse_t)).status_code == 200  # el otro sigue entrando


def test_cli_revocar_y_listar(tmp_path, capsys):
    from vtshow.cli import main
    datos = tmp_path / "datos"
    assert main(["--datos", str(datos), "token", "nuevo", "--cliente", "cocina",
                 "--personaje", "pixela"]) == 0
    token = capsys.readouterr().out.strip().splitlines()[-1]
    assert main(["--datos", str(datos), "token", "listar"]) == 0
    salida = capsys.readouterr().out
    assert "cocina" in salida and "pixela" in salida and token not in salida
    assert main(["--datos", str(datos), "token", "revocar", "--cliente", "cocina",
                 "--personaje", "pixela"]) == 0
    assert "1 token(s)" in capsys.readouterr().out
    assert Tokens.desde_archivo(datos / "secretos" / "tokens.yaml").verificar(token) is None
    assert main(["--datos", str(datos), "token", "revocar", "--cliente", "cocina",
                 "--personaje", "pixela"]) == 1


def test_listar_nunca_muestra_el_hash_completo():
    tokens = Tokens()
    tokens.nuevo("cocina", ["pixela"], nota="de la PC")
    (e,) = tokens.listar()
    assert e["cliente"] == "cocina" and e["personajes"] == ["pixela"]
    assert "cocina" in e["alcances"] and e["creado"] and e["nota"] == "de la PC"
    assert len(e["huella"]) == 8
    assert e["huella"] == tokens.entradas[0]["sha256"][:8]
    assert tokens.entradas[0]["sha256"] not in str(e)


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


def test_el_conductor_reporta_el_estado_del_pod_y_nadie_mas(api, p):
    """El reporte del pod (#28) llega por su propio endpoint y queda en la salud del personaje."""
    cliente, t = api
    reporte = {"pagina_ms": 100, "escena": "YA COMENZAMOS", "audio_db": -18.0, "mediamtx": True, "ffmpeg": True}
    r = cliente.post("/v1/personajes/pixela/pod", json=reporte, headers=h(t["conductor"]))
    assert r.status_code == 200
    guardado, edad = p.salud.reporte_pod()
    assert guardado is not None and guardado.model_dump() == reporte and edad is not None and edad < 1000
    r = cliente.post("/v1/personajes/pixela/pod", json=reporte, headers=h(t["ingesta"]))
    assert r.status_code == 403, "el estado del pod solo lo reporta el Conductor"


def test_el_reporte_del_pod_no_refresca_el_latido_del_conductor(api, p):
    """Reportar el pod no mantiene vivo al Conductor: su latido solo lo mueve su sondeo."""
    cliente, t = api
    assert p.salud.ultimo("conductor") is None
    reporte = {"pagina_ms": 100, "escena": "YA COMENZAMOS", "audio_db": -18.0, "mediamtx": True, "ffmpeg": True}
    r = cliente.post("/v1/personajes/pixela/pod", json=reporte, headers=h(t["conductor"]))
    assert r.status_code == 200
    assert p.salud.ultimo("conductor") is None, "el reporte del pod refrescó el latido del Conductor"
    assert p.salud.ultimo("pod") is not None


def test_el_reporte_del_pod_responde_el_estado_de_la_sesion(api, p):
    """La respuesta de `POST /pod` trae la sesión según el Núcleo: con ella el Conductor
    decide si puede pedir la escena inicial sin pisar un show al aire (#105)."""
    cliente, t = api
    reporte = {"pagina_ms": 100, "escena": "YA COMENZAMOS", "audio_db": -18.0, "mediamtx": True, "ffmpeg": True}
    r = cliente.post("/v1/personajes/pixela/pod", json=reporte, headers=h(t["conductor"]))
    assert r.status_code == 200 and r.json()["sesion"] is None
    ahora = p.reloj.ahora()
    p.abrir_sesion(turno_ref=None, inicio=ahora, fin=ahora + 60 * 60 * 1000)
    r = cliente.post("/v1/personajes/pixela/pod", json=reporte, headers=h(t["conductor"]))
    assert r.status_code == 200 and r.json()["sesion"] == "preflight"


def test_un_reporte_del_pod_mal_formado_se_rechaza_y_no_se_guarda(api, p):
    """Un `audio_db` que no es número es un 422 del modelo tipado, no un TypeError en el preflight."""
    cliente, t = api
    reporte = {"pagina_ms": 100, "escena": "YA COMENZAMOS", "audio_db": "fuerte", "mediamtx": True, "ffmpeg": True}
    r = cliente.post("/v1/personajes/pixela/pod", json=reporte, headers=h(t["conductor"]))
    assert r.status_code == 422
    assert p.salud.reporte_pod() == (None, None)
