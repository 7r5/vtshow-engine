"""Rutas de voz de la API: el Núcleo sintetiza y guarda, quien reproduce recibe el audio listo y verificado."""
import hashlib
from functools import partial

import httpx
import pytest
from fastapi.testclient import TestClient

from vtshow.adaptadores.voz import ReproductorFalso, VozReal
from vtshow.api.app import crear_app
from vtshow.api.auth import Tokens
from vtshow.errores import Rechazado, VozNoDisponible
from vtshow.voz import servicio as modulo_servicio
from vtshow.voz.audio import Audio
from vtshow.voz.cliente import ClienteVoz
from vtshow.voz.servicio import ServicioVoz

from conftest import Mundo, en_vivo, poner_secretos
from dobles_voz import LLAVE, VOZ_ID, VozDeTono, elevenlabs_falso, frecuencia_dominante
from test_sonidero import TRAMOS, sonidero

SONIDERA = {"tono": 0.40, "eco": [0.08, 0.03], "ganancia": 1.9}
RUTA = "/v1/personajes/pixela/voz"


@pytest.fixture(autouse=True)
def sin_keys_del_entorno(monkeypatch):
    for nombre in ("ELEVENLABS_API_KEY", "VTSHOW_VOZ"):
        monkeypatch.delenv(nombre, raising=False)
    monkeypatch.setenv("VTSHOW_VOZ_LOCAL", "murmullo")      # la misma voz de pruebas en cualquier máquina


@pytest.fixture
def api(nucleo):
    tokens = Tokens()
    t = {c: tokens.nuevo(c, ["pixela"]) for c in ["conductor", "ingesta", "cerebro", "cocina", "muse", "panel"]}
    t["conductor_otro"] = tokens.nuevo("conductor", ["otra"])
    app = crear_app(nucleo, tokens, programar_cada_s=None)
    return TestClient(app), t, app


def h(token):
    return {"Authorization": f"Bearer {token}"}


def pedir(cliente, token, texto="Hola a todos los que nos ven", filtro=None, parametros=None):
    return cliente.post(f"{RUTA}/audio", headers=h(token),
                        json={"texto": texto, "filtro": filtro, "filtro_parametros": parametros})


# ── quién puede ───────────────────────────────────────────────────

def test_solo_el_conductor_pide_audio(api):
    cliente, t, _ = api
    assert cliente.post(f"{RUTA}/audio", json={"texto": "Hola"}).status_code == 401
    for quien in ("ingesta", "cerebro", "cocina", "muse", "panel", "conductor_otro"):
        assert pedir(cliente, t[quien]).status_code == 403, quien
        assert cliente.get(f"{RUTA}/estado", headers=h(t[quien])).status_code == 403, quien
    assert pedir(cliente, t["conductor"]).status_code == 200


# ── el audio ──────────────────────────────────────────────────────

def test_el_audio_llega_entero_con_su_firma(api):
    cliente, t, app = api
    app.state.voces["pixela"] = ServicioVoz(VozDeTono(), app.state.nucleo.datos / "voz" / "pixela")
    r = pedir(cliente, t["conductor"], filtro="grave_eco", parametros=SONIDERA)
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    audio = Audio.desde_wav(r.content)
    assert r.headers["x-vtshow-sha256"] == hashlib.sha256(r.content).hexdigest()
    assert r.headers["x-vtshow-duracion-ms"] == str(audio.duracion_ms) == str(65 * 22 + 500)
    assert abs(frecuencia_dominante(audio, 300, 1200) - 80) < 2
    assert r.headers["x-vtshow-cache"] == "fallo" and pedir(cliente, t["conductor"], filtro="grave_eco",
                                                          parametros=SONIDERA).headers["x-vtshow-cache"] == "acierto"


@pytest.mark.parametrize("cuerpo, codigo", [
    ({"texto": "Hola a todos", "filtro": "inexistente"}, "voz_filtro_invalido"),
    ({"texto": "Hola a todos", "filtro": "grave_eco", "filtro_parametros": {"tonos": 0.4}}, "voz_filtro_invalido"),
    ({"texto": "¡¡...!!"}, "voz_texto_invalido"),
])
def test_lo_que_no_se_puede_decir_es_422_con_su_nombre(api, cuerpo, codigo):
    cliente, t, _ = api
    r = cliente.post(f"{RUTA}/audio", headers=h(t["conductor"]), json=cuerpo)
    assert r.status_code == 422 and r.json()["codigo"] == codigo


def test_un_texto_demasiado_largo_no_llega_al_proveedor(api):
    cliente, t, app = api
    voz = VozDeTono()
    app.state.voces["pixela"] = ServicioVoz(voz, app.state.nucleo.datos / "voz" / "pixela")
    assert pedir(cliente, t["conductor"], texto="a" * 2001).status_code == 422 and voz.textos == []


def test_si_el_proveedor_cae_la_respuesta_es_502_y_no_un_audio_inventado(api):
    cliente, t, app = api
    app.state.voces["pixela"] = ServicioVoz(VozDeTono(fallas=9), app.state.nucleo.datos / "voz" / "pixela")
    r = pedir(cliente, t["conductor"])
    assert r.status_code == 502 and r.json()["codigo"] == "voz_proveedor_caido" and "audio" not in r.headers["content-type"]


# ── qué voz suena ─────────────────────────────────────────────────

def test_sin_key_suena_la_voz_de_pruebas_y_el_manager_lo_ve_en_las_alarmas(api, p):
    cliente, t, _ = api
    r = pedir(cliente, t["conductor"])
    assert r.status_code == 200 and r.headers["x-vtshow-voz"] == "local" and r.headers["x-vtshow-de-pruebas"] == "1"
    pedir(cliente, t["conductor"], texto="Otra frase distinta")
    avisos = [a for a in p.salud.alarmas_abiertas() if "voz de pruebas" in a["mensaje"]]
    assert len(avisos) == 1 and avisos[0]["severidad"] == "aviso", "un aviso, no uno por línea"
    estado = cliente.get(f"{RUTA}/estado", headers=h(t["conductor"])).json()
    assert estado["de_pruebas"] is True and estado["proveedor"] == "local" and "key de ElevenLabs" in estado["motivo"]


def test_con_key_y_voz_suena_elevenlabs_con_cache_y_sin_filtrar_secretos(api, datos, p, monkeypatch):
    cliente, t, _ = api
    falso, recibidas = elevenlabs_falso()
    monkeypatch.setattr(modulo_servicio, "ElevenLabs", partial(modulo_servicio.ElevenLabs, cliente=falso))
    poner_secretos(datos, "pixela", {"elevenlabs_voz_id": VOZ_ID})
    (datos / "secretos" / "elevenlabs.yaml").write_text(f"api_key: {LLAVE}\n")

    primera = pedir(cliente, t["conductor"], filtro="grave_eco", parametros=SONIDERA)
    segunda = pedir(cliente, t["conductor"], filtro="grave_eco", parametros=SONIDERA)
    assert primera.headers["x-vtshow-voz"] == "elevenlabs" and primera.headers["x-vtshow-de-pruebas"] == "0"
    assert segunda.headers["x-vtshow-cache"] == "acierto" and segunda.content == primera.content
    assert len(recibidas) == 1 and recibidas[0].headers["xi-api-key"] == LLAVE
    assert not [a for a in p.salud.alarmas_abiertas() if "voz de pruebas" in a["mensaje"]]

    todo = str(dict(primera.headers)) + str(cliente.get(f"{RUTA}/estado", headers=h(t["conductor"])).json())
    assert LLAVE not in todo and VOZ_ID not in todo, "la key y el id de la voz no salen del Núcleo"


def test_precalentar_deja_listas_las_lineas(api):
    cliente, t, app = api
    voz = VozDeTono()
    app.state.voces["pixela"] = ServicioVoz(voz, app.state.nucleo.datos / "voz" / "pixela")
    r = cliente.post(f"{RUTA}/precalentar", headers=h(t["conductor"]), json={"lineas": [
        {"texto": "Hola a todos"}, {"texto": "Hola a todos", "filtro": "grave_eco", "filtro_parametros": SONIDERA}]})
    assert r.json() == {"sintetizadas": 1, "omitidas": 0}
    assert pedir(cliente, t["conductor"], "Hola a todos").headers["x-vtshow-cache"] == "acierto"
    assert cliente.post(f"{RUTA}/precalentar", headers=h(t["conductor"]), json={"lineas": []}).status_code == 422


# ── el cliente ────────────────────────────────────────────────────

def test_el_cliente_recibe_el_mismo_audio_y_sabe_de_donde_salio(api):
    cliente, t, _ = api
    servidor = ClienteVoz("http://testserver", "pixela", t["conductor"], cliente)
    dicho = servidor.audio("Hola a todos los que nos ven", "grave_eco", SONIDERA)
    assert dicho.proveedor == "local" and dicho.de_pruebas and not dicho.desde_cache and dicho.filtro == "grave_eco"
    assert servidor.audio("Hola a todos los que nos ven", "grave_eco", SONIDERA).desde_cache
    assert servidor.estado()["de_pruebas"] is True and servidor.precalentar([("Una más", None, None)]) == 1


def test_el_cliente_no_acepta_un_audio_que_llego_cortado(api):
    cliente, t, _ = api

    def recorta(peticion: httpx.Request) -> httpx.Response:
        real = cliente.request(peticion.method, str(peticion.url), content=peticion.content, headers=peticion.headers)
        return httpx.Response(real.status_code, content=real.content[:-1500], headers={
            k: v for k, v in real.headers.items() if k.lower() not in ("content-length", "content-encoding")})

    servidor = ClienteVoz("http://testserver", "pixela", t["conductor"], httpx.Client(transport=httpx.MockTransport(recorta)))
    with pytest.raises(VozNoDisponible) as e:
        servidor.audio("Hola a todos los que nos ven")
    assert e.value.codigo == "voz_audio_incompleto"


def test_el_cliente_traduce_los_errores_del_servicio(api):
    cliente, t, app = api
    app.state.voces["pixela"] = ServicioVoz(VozDeTono(fallas=9), app.state.nucleo.datos / "voz" / "pixela")
    servidor = ClienteVoz("http://testserver", "pixela", t["conductor"], cliente)
    with pytest.raises(VozNoDisponible) as e:
        servidor.audio("Hola a todos")
    assert e.value.codigo == "voz_proveedor_caido"
    with pytest.raises(Rechazado) as e:
        servidor.audio("Hola a todos", "inexistente")
    assert e.value.codigo == "voz_filtro_invalido"
    sin_permiso = ClienteVoz("http://testserver", "pixela", t["muse"], cliente)
    with pytest.raises(VozNoDisponible) as e:
        sin_permiso.audio("Hola")
    assert e.value.codigo == "sin_permiso"


def test_si_el_servicio_no_responde_la_linea_falla_y_no_se_queda_colgada():
    def caido(peticion):
        raise httpx.ConnectError("sin red")
    servidor = ClienteVoz("http://nas", "pixela", "x", httpx.Client(transport=httpx.MockTransport(caido)))
    with pytest.raises(VozNoDisponible) as e:
        servidor.audio("Hola")
    assert e.value.codigo == "voz_servicio_caido"


def test_el_saludo_sonidero_de_punta_a_punta_por_la_api(api, p, reloj, tmp_path):
    """Conductor → ClienteVoz → API → servicio → filtro: cada tramo llega con la voz aprobada y suena completo."""
    cliente, t, _ = api
    m = Mundo(p, reloj)
    m.voz = VozReal(ClienteVoz("http://testserver", "pixela", t["conductor"], cliente), ReproductorFalso(reloj), reloj)
    en_vivo(p, reloj)
    tid = sonidero(p)
    m.vaciar()
    assert p.fila.detalle(tid)["estado"] == "hecha"
    anuncio, tramo1, tramo2 = m.voz.registro
    for tramo in (tramo1, tramo2):
        assert tramo.dicho.filtro == "grave_eco" and tramo.dicho.de_pruebas
        assert not tramo.cortado and tramo.fin - tramo.inicio == tramo.dicho.duracion_ms
    assert anuncio.dicho.filtro is None
    assert [d.texto for d in m.voz.registro[1:]] == TRAMOS.split("\n\n")


def test_si_el_proveedor_cae_suena_el_respaldo_y_queda_la_alarma(api):
    cliente, t, app = api
    respaldo = VozDeTono(nombre="local", de_pruebas=True, hz=120.0)
    respaldo.huella = "doble-local:1"
    app.state.voces["pixela"] = ServicioVoz(
        VozDeTono(fallas=99), app.state.nucleo.datos / "voz" / "pixela", respaldo=respaldo)
    r = pedir(cliente, t["conductor"])
    assert r.status_code == 200, "la línea no se queda muda"
    assert r.headers["x-vtshow-voz"] == "local" and r.headers["x-vtshow-de-pruebas"] == "1"
    p = app.state.nucleo.personaje("pixela")
    mensajes = [a["mensaje"] for a in p.salud.alarmas_abiertas()]
    assert any("voz local de respaldo" in m for m in mensajes), mensajes
    pedir(cliente, t["conductor"], texto="Otra línea distinta")
    mensajes = [a["mensaje"] for a in p.salud.alarmas_abiertas()]
    assert sum("voz local de respaldo" in m for m in mensajes) == 1, "la alarma no se duplica"


def test_si_el_respaldo_es_el_murmullo_la_alarma_es_la_del_murmullo_y_se_cierra_al_volver(api):
    cliente, t, app = api
    respaldo = VozDeTono(nombre="local", de_pruebas=True, hz=120.0)
    respaldo.huella = "local:murmullo:1"          # el murmullo de pruebas: no se entiende lo que dice
    app.state.voces["pixela"] = ServicioVoz(
        VozDeTono(fallas=1), app.state.nucleo.datos / "voz" / "pixela", respaldo=respaldo)
    r = pedir(cliente, t["conductor"])
    assert r.status_code == 200 and r.headers["x-vtshow-de-respaldo"] == "1"
    p = app.state.nucleo.personaje("pixela")
    mensajes = [a["mensaje"] for a in p.salud.alarmas_abiertas()]
    assert any("murmullo" in m for m in mensajes), mensajes
    assert not any("voz local de respaldo" in m for m in mensajes), "la alarma del murmullo es distinta"
    r = pedir(cliente, t["conductor"], texto="Ya volvió la voz de verdad")
    assert r.headers["x-vtshow-de-respaldo"] == "0" and r.headers["x-vtshow-voz"] == "elevenlabs"
    assert not any("murmullo" in a["mensaje"] for a in p.salud.alarmas_abiertas()), \
        "la alarma del murmullo también se resuelve al volver el proveedor"


def test_cuando_el_proveedor_vuelve_la_alarma_de_respaldo_se_cierra(api):
    cliente, t, app = api
    respaldo = VozDeTono(nombre="local", de_pruebas=True, hz=120.0)
    respaldo.huella = "doble-local:1"
    s = ServicioVoz(VozDeTono(fallas=2), app.state.nucleo.datos / "voz" / "pixela", respaldo=respaldo)
    app.state.voces["pixela"] = s
    r = pedir(cliente, t["conductor"])
    assert r.headers["x-vtshow-de-respaldo"] == "1"
    p = app.state.nucleo.personaje("pixela")
    assert any("voz local de respaldo" in a["mensaje"] for a in p.salud.alarmas_abiertas())
    dicho = ClienteVoz("http://testserver", "pixela", t["conductor"], cliente).audio("Otra por el cliente")
    assert dicho.de_respaldo, "el cliente remoto también sabe que sonó el respaldo"
    r = pedir(cliente, t["conductor"], texto="Ya volvió la voz de verdad")
    assert r.headers["x-vtshow-de-respaldo"] == "0" and r.headers["x-vtshow-voz"] == "elevenlabs"
    assert not any("voz local de respaldo" in a["mensaje"] for a in p.salud.alarmas_abiertas()), \
        "la alarma se resolvió al volver el proveedor"
    s.sintetizador.fallas = 1
    r = pedir(cliente, t["conductor"], texto="Se cayó otra vez")
    assert r.headers["x-vtshow-de-respaldo"] == "1"
    assert any("voz local de respaldo" in a["mensaje"] for a in p.salud.alarmas_abiertas()), \
        "la clave quedó libre: la caída nueva vuelve a avisar"
