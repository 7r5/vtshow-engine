"""El Cerebro con Meta (Muse Ember) como segundo proveedor, contra un Meta de mentiras que exige el contrato.

Lo que se prueba es lo que es nuestro: la petición de Chat Completions de Meta (con sus diferencias con OpenAI, que
darían un 400), cómo se entiende su respuesta y sus errores, que el cambio de perfil (gpt ↔ ember) cambie de verdad
a quién se le llama sin cambiar los topes ni dejar de contar el gasto, que cada key vaya solo a su proveedor, y que
al aire nunca salga el nombre de lo que mueve a la VTuber. Que Meta hoy conteste exactamente así solo lo confirma
`vtshow cerebro probar --perfil ember` con su key real (el 2026-12-21 la cuenta devolvió 402
`billing_not_configured` y las dos llamadas que faltan del #37 quedaron bloqueadas por facturación).
"""
import io
import json
import stat

import httpx
import pytest

from vtshow import cli
from vtshow.adaptadores.meta_falso import LLAVE_DE_PRUEBA, NO_SOPORTADOS, MetaFalso
from vtshow.adaptadores.openai_falso import OpenAIFalso
from vtshow.api.app import crear_app
from vtshow.api.auth import Tokens
from vtshow.cerebro import prompt, servicio
from vtshow.cerebro.backend import BackendHttp, BackendLocal
from vtshow.cerebro.cliente_meta import BASE as BASE_META, ClienteMeta, armar_peticion
from vtshow.cerebro.cliente_openai import BASE as BASE_OPENAI, ClienteOpenAI
from vtshow.cerebro.esquema import anulables_con_anyof, esquema_redaccion, esquema_turno, estricto_valido_meta
from vtshow.cerebro.secretos import Llave, SinLlave, cargar_llave, guardar_llave, ocultar, ruta_de_llave
from vtshow.cerebro.trabajador import Cerebro
from vtshow.errores import Rechazado
from vtshow.nucleo import cerebro, consumo
from vtshow.nucleo.eventos import Evento, procesar
from vtshow.personajes.paquete import CerebroYaml, Precio
from vtshow.reloj import HORA, MINUTO, SEGUNDO, RelojFalso
from vtshow.simulacion import Escenario, Simulacion

from conftest import chat, en_vivo, nuevo_nucleo

EMBER = "muse-ember-1.1"


@pytest.fixture
def srv() -> MetaFalso:
    return MetaFalso()


@pytest.fixture
def cfg_ember(p) -> CerebroYaml:
    return p.paquete.cerebro.con_perfil("ember")


@pytest.fixture
def cere(p, srv, reloj, cfg_ember) -> Cerebro:
    en_vivo(p, reloj)
    return Cerebro(BackendLocal(p, cerebro=cfg_ember), srv.cliente(), reloj, slug="pixela")


def hola(p, usuario="Pedrito", texto="hola Pixela, ¿cómo estás hoy?") -> int:
    return chat(p, usuario, texto)["interaccion_id"]


def filas(p) -> list[dict]:
    return [dict(f) for f in p.db.todos("SELECT * FROM consumo_llm ORDER BY id")]


def alarmas(p) -> list[dict]:
    return [dict(f) for f in p.db.todos("SELECT * FROM alarmas WHERE resuelta_en IS NULL AND fuente = 'cerebro' ORDER BY id")]


def ciclos(cere, reloj, n, cada_ms=SEGUNDO):
    salida = []
    for _ in range(n):
        salida.append(cere.turno())
        reloj.avanzar(cada_ms)
    return salida


# ── la petición: el contrato de Chat Completions de Meta ──────────

def test_la_peticion_cumple_el_contrato_de_chat_completions_de_meta(p, srv, cere):
    hola(p)
    assert cere.turno() == "hablo"
    c = srv.peticiones[0]
    assert c["model"] == EMBER and c["max_completion_tokens"] == 1200
    assert [m["role"] for m in c["messages"]] == ["developer", "user"]
    js = c["response_format"]["json_schema"]
    assert c["response_format"]["type"] == "json_schema" and js["strict"] is True and js["name"] == "turno_del_cerebro"
    assert c["reasoning_effort"] == "low" and c["prompt_cache_key"] == "vtshow-pixela" and "temperature" not in c
    assert not [campo for campo in NO_SOPORTADOS if campo in c], "nada de lo que Meta rechaza con 400"
    assert srv.cabeceras[0]["authorization"] == f"Bearer {LLAVE_DE_PRUEBA}"


def test_el_razonamiento_de_ember_siempre_va_explicito_nunca_none_ni_ausente():
    """Sin `reasoning_effort` Meta piensa al máximo (lento, caro, a veces 504); «none» da 400 en un modelo que razona."""
    datos = dict(modelo=EMBER, proveedor="meta")
    for malo in (None, "none"):
        with pytest.raises(ValueError, match="Meta"):
            CerebroYaml(**datos, razonamiento=malo)
        with pytest.raises(ValueError, match="reasoning_effort explícito"):
            armar_peticion(modelo=EMBER, fijo="a", variable="b", nombre_esquema="x", esquema=esquema_redaccion(),
                           max_salida=100, razonamiento=malo, temperatura=None, clave_cache="k")
    for bueno in ("minimal", "low", "medium", "high", "xhigh", "max"):
        assert CerebroYaml(**datos, razonamiento=bueno).razonamiento == bueno
    with pytest.raises(ValueError, match="OpenAI"):
        CerebroYaml(modelo="gpt-6-luna", razonamiento="minimal")            # «minimal» es de Meta


def test_el_servidor_falso_de_meta_rechaza_lo_que_la_api_real_rechazaria(srv):
    srv.redaccion_fija = "Hola"
    http = httpx.Client(transport=srv.transporte(), base_url=BASE_META,
                        headers={"Authorization": f"Bearer {LLAVE_DE_PRUEBA}"})
    pedido = 'LLAMADA: redaccion\n{"redaccion": {}}'
    base = {"model": EMBER, "messages": [{"role": "developer", "content": "a"}, {"role": "user", "content": pedido}],
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "x", "strict": True, "schema": esquema_redaccion()}},
            "max_completion_tokens": 50, "reasoning_effort": "low", "prompt_cache_key": "k"}
    assert http.post("/chat/completions", json=base).status_code == 200
    raiz_con_anyof = {**esquema_redaccion(), "anyOf": [{"type": "object"}]}
    malas = [{"max_output_tokens": 50}, {"max_tokens": 50}, {"store": False}, {"reasoning_effort": "none"},
             {"stop": ["x"]}, {"n": 2}, {"frequency_penalty": 0.5}, {"text": {"format": {}}}, {"input": []},
             {"model": "muse-ember-9"}, {"max_completion_tokens": None}, {"prompt_cache_key": ""},
             {"response_format": {"type": "json_object"}},
             {"response_format": {"type": "json_schema", "json_schema": {"name": "x", "strict": False,
                                                                           "schema": esquema_redaccion()}}},
             {"response_format": {"type": "json_schema", "json_schema": {"name": "x", "strict": True,
                                                                           "schema": raiz_con_anyof}}}]
    for cambio in malas:
        r = http.post("/chat/completions", json={**base, **cambio})
        assert r.status_code == 400, cambio
    sin_razonar = {k: v for k, v in base.items() if k != "reasoning_effort"}
    assert http.post("/chat/completions", json=sin_razonar).status_code == 400
    assert http.post("/responses", json=base).status_code == 404, "Meta contesta con cuerpo vacío a una ruta que no existe"
    sin_llave = httpx.Client(transport=srv.transporte(), base_url=BASE_META)
    assert sin_llave.post("/chat/completions", json=base).status_code == 401


def test_el_modo_estricto_de_meta_acepta_nuestros_esquemas_y_detecta_lo_que_no():
    assert estricto_valido_meta(esquema_turno(["neutral", "feliz"], ["instagram"])) == []
    assert estricto_valido_meta(esquema_redaccion()) == []
    for palabra in ("anyOf", "oneOf", "allOf", "enum", "not"):
        roto = esquema_redaccion()
        roto[palabra] = [{"type": "object"}]
        assert any("raíz" in x for x in estricto_valido_meta(roto)), palabra
    roto = esquema_turno(["neutral"], [])
    roto["properties"]["texto"] = {"oneOf": [{"type": "string"}, {"type": "null"}]}
    assert any("oneOf" in x for x in estricto_valido_meta(roto))
    roto = esquema_redaccion()
    roto["properties"]["texto"] = {"type": "string", "enum": [str(i) for i in range(1001)]}
    assert any("enum" in x for x in estricto_valido_meta(roto))
    hondo = {"type": "object", "additionalProperties": False, "required": ["a"], "properties": {}}
    nodo = hondo
    for _ in range(11):
        nodo["properties"]["a"] = {"type": "object", "additionalProperties": False, "required": ["a"], "properties": {}}
        nodo = nodo["properties"]["a"]
    assert any("niveles" in x for x in estricto_valido_meta(hondo))


def test_los_nulos_van_con_anyof_porque_es_lo_que_meta_documenta(p, srv, cere):
    hola(p)
    assert cere.turno() == "hablo"
    enviado = srv.peticiones[0]["response_format"]["json_schema"]["schema"]
    assert enviado["properties"]["emocion"]["anyOf"][1] == {"type": "null"}
    assert "null" not in json.dumps(enviado).replace('{"type": "null"}', ""), "ni uniones de tipos ni null en un enum"
    assert not [x for x in json.dumps(enviado).split('"type": ') if x.startswith("[")], "ninguna unión de tipos"
    original = esquema_turno(["neutral"], ["x"])
    assert anulables_con_anyof(original) != original and original["properties"]["emocion"]["type"] == ["string", "null"], \
        "la copia no toca el esquema que usa OpenAI"


def test_la_temperatura_solo_viaja_si_el_personaje_la_pide(p, srv, reloj, cfg_ember):
    en_vivo(p, reloj)
    cfg_ember.temperatura = 0.7
    c = Cerebro(BackendLocal(p, cerebro=cfg_ember), srv.cliente(), reloj, slug="pixela")
    hola(p)
    c.turno()
    assert srv.peticiones[0]["temperature"] == 0.7


# ── la respuesta y sus errores ────────────────────────────────────

def test_el_uso_se_lee_del_formato_de_meta_y_la_segunda_llamada_aprovecha_la_cache(p, srv, cere, reloj):
    hola(p, "Uno", "hola Pixela, ¿cómo vas?")
    cere.turno()
    reloj.avanzar(5 * SEGUNDO)
    procesar(p, Evento("twitch", "sub", "sub-1", "tw-u9", "Lupita"))
    cere.redactar_pendientes()
    a, b = filas(p)[:2]
    assert a["modelo"] == b["modelo"] == EMBER
    assert a["cacheados_tokens"] == 0 and b["cacheados_tokens"] > 0.8 * b["entrada_tokens"]
    assert b["costo_microusd"] < a["costo_microusd"] / 2
    assert a["entrada_tokens"] > 1000 and a["salida_tokens"] > 0


def entender(**uso):
    """La respuesta de Meta con ese `usage`, tal cual la entiende el cliente."""
    cliente = ClienteMeta(Llave(LLAVE_DE_PRUEBA), http=httpx.Client(transport=MetaFalso().transporte(), base_url=BASE_META))
    cuerpo = {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}], "usage": uso}
    return cliente._entender(cuerpo, 200)


def test_el_razonamiento_se_cobra_como_salida_ni_de_menos_ni_doble():
    """La primera prueba real (2026-12-17) mostró `completion_tokens_details.reasoning_tokens` y `total_tokens`, pero
    no si el razonamiento ya va dentro de `completion_tokens`. Si va dentro, no se suma; si el total demuestra que va
    aparte (total = entrada + salida + razonamiento), se suma; y sin esos números no se inventa nada."""
    detalle = {"reasoning_tokens": 200}
    dentro = entender(prompt_tokens=1000, completion_tokens=300, total_tokens=1300, completion_tokens_details=detalle)
    aparte = entender(prompt_tokens=1000, completion_tokens=100, total_tokens=1300, completion_tokens_details=detalle)
    sin_total = entender(prompt_tokens=1000, completion_tokens=100, completion_tokens_details=detalle)
    sin_razonar = entender(prompt_tokens=1000, completion_tokens=100, total_tokens=1100)
    assert dentro.salida == 300, "ya venía dentro: no se cuenta doble"
    assert aparte.salida == 300, "venía aparte: se cobra como salida"
    assert sin_total.salida == 100 and sin_razonar.salida == 100, "sin el dato no se inventa"
    assert aparte.entrada == 1000 and aparte.extra["conteos_de_uso"]["reasoning_tokens"] == 200


# ── la forma real de la respuesta de Meta (issue #37) ──────────
# La forma y los conteos salen de la llamada real del 2026-12-17 pegada en el issue #37 (campos y números,
# nunca el texto de la respuesta ni identificadores): el cuerpo completo de Chat Completions, con
# `prompt_tokens_details.cached_tokens` y `completion_tokens_details.reasoning_tokens`, tal como lo devolvió
# la API. Lo que no se pudo repetir en vivo (la cuenta quedó sin facturación, 402) se prueba con esta forma.

USO_REAL_37 = {"prompt_tokens": 8344, "completion_tokens": 248, "total_tokens": 8592,
               "prompt_tokens_details": {"cached_tokens": 0},
               "completion_tokens_details": {"reasoning_tokens": 180}}


def _cliente_con_cuerpo(cuerpo: dict) -> ClienteMeta:
    def manejar(_peticion: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=cuerpo)
    http = httpx.Client(transport=httpx.MockTransport(manejar), base_url=BASE_META)
    return ClienteMeta(Llave(LLAVE_DE_PRUEBA), http=http)


def _cuerpo_real(*, mensaje: dict, fin: str | None, uso: dict) -> dict:
    return {"id": "chatcmpl-forma-real", "object": "chat.completion", "created": 0, "model": EMBER,
            "choices": [{"index": 0, "message": mensaje, "finish_reason": fin}], "usage": uso}


def _intentar_con(cliente: ClienteMeta):
    peticion = cliente.armar(modelo=EMBER, fijo="fijo", variable="variable", nombre_esquema="redaccion",
                             esquema=esquema_redaccion(), max_salida=1200, razonamiento="low",
                             temperatura=None, clave_cache="vtshow-pixela")
    return cliente.intentar(peticion)


def test_la_forma_real_de_la_respuesta_se_entiende_y_no_cuenta_doble():
    """La respuesta real del 2026-12-17, con su forma completa: el razonamiento (180) ya viene dentro de
    `completion_tokens` (248) y el total cuadra (8344 + 248 = 8592): la salida se queda en 248, no en 428."""
    cuerpo = _cuerpo_real(mensaje={"role": "assistant", "content": '{"accion": "hablar"}', "refusal": None},
                          fin="stop", uso=dict(USO_REAL_37))
    r = _intentar_con(_cliente_con_cuerpo(cuerpo))
    assert r.ok and r.resultado == "ok" and r.datos == {"accion": "hablar"}
    assert r.entrada == 8344 and r.salida == 248 and r.cacheados == 0
    assert r.extra["conteos_de_uso"] == {"prompt_tokens": 8344, "completion_tokens": 248, "total_tokens": 8592,
                                         "cached_tokens": 0, "reasoning_tokens": 180}
    for campo in ("prompt_tokens_details.cached_tokens", "completion_tokens_details.reasoning_tokens",
                  "prompt_tokens", "completion_tokens", "total_tokens"):
        assert campo in r.extra["campos_de_uso"]


def test_la_forma_real_con_corte_por_largo_es_incompleto_y_cuenta_lo_gastado():
    """Con `finish_reason: length` la forma real trae el tope consumido (razonamiento incluido): se anota
    como incompleto y la salida contada es la de `completion_tokens`, sin sumar el razonamiento otra vez."""
    uso = {"prompt_tokens": 8344, "completion_tokens": 1200, "total_tokens": 9544,
           "prompt_tokens_details": {"cached_tokens": 0},
           "completion_tokens_details": {"reasoning_tokens": 1180}}
    cuerpo = _cuerpo_real(mensaje={"role": "assistant", "content": "", "refusal": None}, fin="length", uso=uso)
    r = _intentar_con(_cliente_con_cuerpo(cuerpo))
    assert r.resultado == "incompleto" and r.detalle == "incompleto:length" and not r.ok
    assert r.entrada == 8344 and r.salida == 1200


def test_la_forma_real_de_un_rechazo_se_anota_como_rechazo():
    """El rechazo suave viaja en `message.refusal` (con `finish_reason: stop`), y el de filtro en
    `finish_reason: content_filter`: las dos formas reales se anotan como rechazo del modelo."""
    suave = _cuerpo_real(mensaje={"role": "assistant", "content": None, "refusal": "No puedo ayudar con eso."},
                         fin="stop", uso=dict(USO_REAL_37))
    r = _intentar_con(_cliente_con_cuerpo(suave))
    assert r.resultado == "rechazo_del_modelo" and r.detalle == "refusal" and not r.ok
    filtro = _cuerpo_real(mensaje={"role": "assistant", "content": None, "refusal": None},
                          fin="content_filter", uso=dict(USO_REAL_37))
    r = _intentar_con(_cliente_con_cuerpo(filtro))
    assert r.resultado == "rechazo_del_modelo" and r.detalle == "content_filter" and not r.ok


def test_probar_imprime_los_conteos_y_dice_donde_viene_el_razonamiento(nucleo, datos, personajes_dir, reloj):
    for aparte, frase in ((False, "ya viene dentro de completion_tokens"), (True, "viene aparte de completion_tokens")):
        srv = MetaFalso(razonamiento_tokens=150, razonamiento_aparte=aparte)
        codigo, texto = resultado_de_probar(datos, personajes_dir, reloj, perfil="ember", cliente=srv.cliente())
        assert codigo == 0 and "conteos de la API:" in texto and "reasoning_tokens 150" in texto
        assert "prompt_tokens" in texto and "completion_tokens" in texto and "total_tokens" in texto
        assert f"razonamiento: {frase}" in texto
        assert ("viene aparte" in texto) is aparte


def test_el_costo_de_ember_sale_de_la_pagina_de_precios_de_meta(p):
    """dev.meta.ai/docs/pricing-rate-limits, 2026-12-16 (USD por millón): si Meta cambia, se cambia aquí y en el yaml."""
    precios = p.paquete.cerebro.precios
    assert precios["muse-ember-1.1"] == Precio(entrada=0.07, cacheada=0.002, salida=0.35)
    assert precios["muse-ember-1.0"] == Precio(entrada=0.10, cacheada=0.004, salida=0.50)
    ember = precios[EMBER]
    assert consumo.costo_microusd(ember, entrada=1_000_000, cacheados=0, salida=0) == 70_000
    assert consumo.costo_microusd(ember, entrada=1_000_000, cacheados=1_000_000, salida=0) == 2_000
    assert consumo.costo_microusd(ember, entrada=0, cacheados=0, salida=1_000_000) == 350_000


@pytest.mark.parametrize("falla, resultado, detalle", [
    ("incompleto", "incompleto", "incompleto:length"), ("refusal", "rechazo_del_modelo", "refusal"),
    ("content_filter", "rechazo_del_modelo", "content_filter"), ("json_malo", "json_invalido", "no_es_json"),
    ("sin_texto", "json_invalido", "sin_texto")])
def test_una_salida_inservible_de_meta_se_anota_y_el_cerebro_no_se_atora(p, srv, cere, falla, resultado, detalle):
    hola(p)
    srv.fallas.extend([falla] * 2)
    cere.turno()
    assert [f["resultado"] for f in filas(p)] == [resultado, resultado]
    assert filas(p)[0]["detalle"] == detalle
    assert cere.turno() == "sin_trabajo" and len(srv.peticiones) == 2, "los mensajes se ignoran: no insiste con ellos"


def test_un_cuerpo_que_no_es_el_de_chat_completions_no_rompe_nada(p, srv, cere, monkeypatch):
    hola(p)
    for cuerpo in ([], {"choices": []}, {"choices": ["x"]}, {"choices": [{"message": {"content": "[1]"}}]}):
        r = cere.llamador.cliente._entender(cuerpo, 200)
        assert r.resultado == "json_invalido" and not r.ok, cuerpo
    r = cere.llamador.cliente._entender({"choices": [{"message": {"content": "{}"}, "finish_reason": "tool_calls"}]}, 200)
    assert r.resultado == "json_invalido" and r.detalle == "finish:tool_calls"


@pytest.mark.parametrize("falla, estado, codigo", [("sin_saldo", 402, "billing_not_configured"),
                                                   ("http401", 401, "invalid_api_key")])
def test_una_key_mala_o_sin_saldo_abre_el_circuito_de_inmediato_y_dice_donde_mirar(p, srv, cere, reloj, falla, estado,
                                                                                    codigo):
    hola(p)
    srv.fallas.append(falla)
    assert cere.turno() == "error"
    assert filas(p)[0]["detalle"] == f"{estado}:{codigo}" and filas(p)[0]["resultado"] == "error_http"
    a = alarmas(p)
    assert len(a) == 1 and a[0]["severidad"] == "critica" and "Meta rechazó" in a[0]["mensaje"]
    assert "meta.yaml" in a[0]["mensaje"] and "openai.yaml" not in a[0]["mensaje"] and "900 s" in a[0]["mensaje"]
    assert LLAVE_DE_PRUEBA[:10] not in json.dumps(a)
    reloj.avanzar(10 * MINUTO)
    assert cere.turno() == "bloqueado:corta_circuito" and len(srv.peticiones) == 1


@pytest.mark.parametrize("falla", ["http500", "http503", "http504"])
def test_las_fallas_de_meta_pasajeras_cuentan_y_a_la_cuarta_se_deja_de_insistir(p, srv, cere, reloj, falla):
    hola(p)
    srv.fallas.extend([falla] * 4)
    assert ciclos(cere, reloj, 4) == ["error"] * 4 and len(srv.peticiones) == 4
    a = alarmas(p)
    assert len(a) == 1 and "Meta viene fallando" in a[0]["mensaje"]
    assert ciclos(cere, reloj, 20)[0] == "bloqueado:corta_circuito" and len(srv.peticiones) == 4


def test_un_429_de_meta_no_es_fatal_y_guarda_cuanto_esperar(p, srv, cere):
    hola(p)
    srv.fallas.append("http429")
    assert cere.turno() == "error" and not alarmas(p) and cere.llamador.circuito.fallas == 1
    assert filas(p)[0]["detalle"] == "429:rate_limit_exceeded"
    r = ClienteMeta(Llave(LLAVE_DE_PRUEBA), http=httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(429, headers={"retry-after": "7"}, json={})),
        base_url=BASE_META)).intentar({"model": EMBER})
    assert r.reintentar_en_s == 7.0 and not r.fatal


def test_un_error_de_meta_nunca_copia_su_texto_ni_pedazos_del_prompt(p, srv, cere):
    hola(p, "Pedrito", "hola Pixela, esto es privado: SECRETO-DEL-FAN")
    srv.fallas.append("http400")
    cere.turno()
    volcado = json.dumps(filas(p)) + json.dumps(alarmas(p))
    assert filas(p)[0]["detalle"] == "400:invalid_request" and "SECRETO-DEL-FAN" not in volcado
    assert "mala petición" not in volcado


# ── cambiar de un LLM al otro ─────────────────────────────────────

def test_el_cerebro_yaml_de_pixela_trae_los_dos_perfiles_y_gpt_sigue_en_uso(p):
    c = p.paquete.cerebro
    assert (c.perfil, c.proveedor, c.modelo) == ("gpt", "openai", "gpt-6-luna") and c.max_salida_tokens == 500
    e = c.con_perfil("ember")
    assert (e.perfil, e.proveedor, e.modelo, e.razonamiento) == ("ember", "meta", EMBER, "low")
    assert e.max_salida_tokens == 1200 and e.espera_max_s == 30
    assert e.presupuesto == c.presupuesto and e.corta_circuito == c.corta_circuito, "los topes son del personaje"
    assert c.con_perfil("gpt").modelo == "gpt-6-luna" and e.con_perfil("gpt").max_salida_tokens == 500, \
        "volver de un perfil a otro no arrastra lo del anterior"
    assert c.con_perfil(None).perfil is None and c.para("meta").perfil == "ember" and c.para("openai") is c


def test_cambiar_el_perfil_en_el_yaml_cambia_a_quien_se_le_llama(personajes_dir, datos, reloj):
    import yaml
    ruta = personajes_dir / "pixela" / "cerebro.yaml"
    d = yaml.safe_load(ruta.read_text())
    d["perfil"] = "ember"
    ruta.write_text(yaml.safe_dump(d, allow_unicode=True))
    n = nuevo_nucleo(datos, personajes_dir, reloj)
    n.alta_personaje("pixela")
    p = n.personaje("pixela")
    assert (p.paquete.cerebro.proveedor, p.paquete.cerebro.modelo) == ("meta", EMBER)
    assert BackendLocal(p).config()["proveedor"] == "meta" and BackendLocal(p).config()["modelo"] == EMBER


def test_un_perfil_que_no_existe_o_mal_escrito_se_detecta_al_validar(personajes_dir):
    import yaml
    from vtshow.personajes import validar
    ruta = personajes_dir / "pixela" / "cerebro.yaml"
    original = yaml.safe_load(ruta.read_text())
    assert validar(personajes_dir / "pixela") == []
    for cambio, texto in (({"perfil": "otro"}, "no existe"),
                          ({"perfiles": {**original["perfiles"], "ember": {**original["perfiles"]["ember"],
                                                                           "razonamento": "low"}}}, "razonamento"),
                          ({"perfiles": {**original["perfiles"], "ember": {**original["perfiles"]["ember"],
                                                                           "razonamiento": "none"}}}, "Meta"),
                          ({"perfiles": {**original["perfiles"], "ember": {**original["perfiles"]["ember"],
                                                                           "modelo": "muse-sin-precio"}}}, "precio")):
        ruta.write_text(yaml.safe_dump({**original, **cambio}, allow_unicode=True))
        problemas = validar(personajes_dir / "pixela")
        assert problemas and texto in " ".join(problemas), (cambio, problemas)


def test_el_perfil_que_no_esta_en_uso_tambien_se_valida(personajes_dir):
    """El día que se cambie a ember no debe ser el día que se descubra que su perfil está roto."""
    import yaml
    from vtshow.personajes import validar
    ruta = personajes_dir / "pixela" / "cerebro.yaml"
    d = yaml.safe_load(ruta.read_text())
    d["perfiles"]["ember"]["razonamiento"] = None
    d["perfiles"]["ember"]["modelo"] = "muse-sin-precio"
    ruta.write_text(yaml.safe_dump(d, allow_unicode=True))
    assert d["perfil"] == "gpt" and validar(personajes_dir / "pixela")


def test_el_gasto_cuenta_junto_al_cambiar_de_proveedor_y_el_tope_manda_sobre_los_dos(p, srv, cere):
    consumo.registrar(p, proposito="turno", modelo="gpt-6-luna", resultado="ok", entrada=10_000_000, salida=0)
    hola(p)
    assert cere.turno() == "bloqueado:tope_diario" and srv.peticiones == [], "lo gastado con OpenAI ya cuenta"
    assert filas(p)[-1]["modelo"] == "gpt-6-luna" and len(filas(p)) == 1


def test_con_los_dos_se_registra_cada_llamada_con_su_modelo_y_su_precio(p, reloj):
    en_vivo(p, reloj)
    openai, meta = OpenAIFalso(), MetaFalso()
    base = p.paquete.cerebro
    a = Cerebro(BackendLocal(p, cerebro=base), openai.cliente(), reloj, slug="pixela")
    b = Cerebro(BackendLocal(p, cerebro=base.con_perfil("ember")), meta.cliente(), reloj, slug="pixela")
    hola(p, "Uno", "hola Pixela, ¿cómo vas hoy por aquí?")
    assert a.turno() == "hablo"
    p.db.ejecutar("UPDATE tareas SET estado = 'hecha' WHERE origen = 'cerebro' AND estado = 'pendiente'")
    reloj.avanzar(30 * SEGUNDO)
    hola(p, "Dos", "hola Pixela, ¿qué vas a cantar hoy?")
    assert b.turno() == "hablo"
    assert [f["modelo"] for f in filas(p)] == ["gpt-6-luna", EMBER]
    assert len(openai.peticiones) == len(meta.peticiones) == 1
    assert "messages" not in openai.peticiones[0] and "input" not in meta.peticiones[0]
    assert filas(p)[1]["costo_microusd"] < filas(p)[0]["costo_microusd"], "Ember cuesta menos que gpt-6-luna"


# ── la key: una por proveedor, cada una solo a su casa ────────────

def test_cada_cliente_manda_su_key_solo_a_su_proveedor():
    assert str(ClienteMeta(Llave(LLAVE_DE_PRUEBA)).http.base_url).rstrip("/") == "https://api.meta.ai/v1"
    assert str(ClienteOpenAI(Llave("sk-prueba-0123456789abcdefghij")).http.base_url).rstrip("/") == "https://api.openai.com/v1"
    assert BASE_META != BASE_OPENAI


def test_la_key_de_meta_viaja_solo_en_la_cabecera_y_una_mala_no_deja_rastro(p, srv, reloj, cfg_ember, caplog):
    en_vivo(p, reloj)
    mala = "LLM_1111111111111111_pruebamalisima0000000000"
    c = Cerebro(BackendLocal(p, cerebro=cfg_ember), srv.cliente(Llave(mala)), reloj, llave=Llave(mala), slug="pixela")
    hola(p)
    with caplog.at_level("DEBUG"):
        c.turno()
    volcado = json.dumps(filas(p)) + json.dumps(alarmas(p)) + caplog.text + json.dumps(dict(c.metricas))
    assert mala not in volcado and mala[:20] not in volcado and "Invalid API key" not in volcado
    assert filas(p)[0]["detalle"] == "401:invalid_api_key"
    assert mala not in json.dumps(srv.peticiones) and srv.cabeceras[0]["authorization"] == f"Bearer {mala}"


def test_ocultar_tacha_las_keys_de_meta_y_de_openai():
    llave = Llave("clave-rara-sin-prefijo-123")
    texto = "falló con LLM_1607358788850350_pruebaAbCdEfGhIjKlMnOp y sk-proj-AAAAAAAAAAAAAAAA y clave-rara-sin-prefijo-123"
    assert ocultar(texto, llave) == "falló con «key» y «key» y «key»"
    assert ocultar("el modelo LLM_pequeño y sin números LLM_x", llave) == "el modelo LLM_pequeño y sin números LLM_x"


def test_leer_y_guardar_la_key_de_meta_en_su_propio_archivo(tmp_path):
    with pytest.raises(SinLlave, match="meta.yaml") as e:
        cargar_llave(tmp_path, {}, "meta")
    assert "openai.yaml" not in str(e.value) and "--proveedor meta" in str(e.value)
    ruta = guardar_llave(tmp_path, "  LLM_0000000000000000_prueba0123456789\n", "meta")
    assert ruta == tmp_path / "secretos" / "meta.yaml" and stat.S_IMODE(ruta.stat().st_mode) == 0o600
    assert cargar_llave(tmp_path, {}, "meta").valor() == "LLM_0000000000000000_prueba0123456789"
    otra = tmp_path / "docker-secret"
    otra.write_text("LLM_0000000000000000_pruebaDESDEUNARCHIVO\n")
    assert ruta_de_llave(tmp_path, {"META_API_KEY_FILE": str(otra)}, "meta") == otra
    assert ruta_de_llave(tmp_path, {"META_API_KEY_FILE": str(otra)}, "openai") == tmp_path / "secretos" / "openai.yaml"
    with pytest.raises(SinLlave, match="desconocido"):
        cargar_llave(tmp_path, {}, "otro")


def test_la_key_de_un_proveedor_nunca_se_usa_con_el_otro(tmp_path):
    guardar_llave(tmp_path, "sk-prueba-SOLOPARAOPENAI123456", "openai")
    with pytest.raises(SinLlave, match="meta.yaml"):
        cargar_llave(tmp_path, {}, "meta")
    assert cargar_llave(tmp_path, {"OPENAI_API_KEY_FILE": str(tmp_path / "secretos" / "openai.yaml")}, "openai")
    guardar_llave(tmp_path, "LLM_0000000000000000_pruebaSOLOMETA", "meta")
    assert cargar_llave(tmp_path, {}, "openai").valor() == "sk-prueba-SOLOPARAOPENAI123456"
    assert cargar_llave(tmp_path, {}, "meta").valor() == "LLM_0000000000000000_pruebaSOLOMETA"


def test_la_alarma_de_la_api_tacha_una_key_de_meta(nucleo):
    from fastapi.testclient import TestClient
    p = nucleo.personaje("pixela")
    tokens = Tokens()
    token = tokens.nuevo("cerebro", ["pixela"])
    cliente = TestClient(crear_app(nucleo, tokens, programar_cada_s=None))
    r = cliente.post("/v1/personajes/pixela/cerebro/alarmas", headers={"Authorization": f"Bearer {token}"},
                     json={"severidad": "aviso", "mensaje": "falló con LLM_1607358788850350_pruebaAbCdEfGhIjKlMnOp"})
    assert r.status_code == 200
    guardado = json.dumps([dict(f) for f in p.db.todos("SELECT * FROM alarmas")], ensure_ascii=False)
    assert "pruebaAbCdEf" not in guardado and "«key»" in guardado


def test_git_ignora_la_key_de_meta_y_el_compose_no_la_pone_en_el_entorno():
    import subprocess
    from conftest import RAIZ
    if not (RAIZ / ".git").exists():
        pytest.skip("sin repositorio")
    r = subprocess.run(["git", "check-ignore", "datos/secretos/meta.yaml", "datos/secretos/meta.key"], cwd=RAIZ,
                       capture_output=True, text=True)
    assert set(r.stdout.split()) == {"datos/secretos/meta.yaml", "datos/secretos/meta.key"}
    compose = (RAIZ / "despliegue" / "compose.yaml").read_text()
    assert "META_API_KEY:" not in compose and "META_API_KEY=" not in compose, "la key va en un archivo, no en el entorno"
    assert "LLM_" not in compose and "LLM_" not in (RAIZ / "despliegue" / ".env.ejemplo").read_text()


def test_el_compose_monta_a_cada_servicio_solo_la_key_de_su_proveedor():
    import yaml
    from conftest import RAIZ
    servicios = yaml.safe_load((RAIZ / "despliegue" / "compose.yaml").read_text())["services"]
    esperado = {"cerebro": ("openai.yaml", "OPENAI_API_KEY_FILE", "cerebro"),
                "cerebro-meta": ("meta.yaml", "META_API_KEY_FILE", "cerebro-meta")}
    for nombre, (archivo, variable, perfil) in esperado.items():
        s = servicios[nombre]
        assert s["profiles"] == [perfil], "opcional: no arranca con un `up` normal"
        personajes = [v for v in s["volumes"] if v["target"] == "/app/personajes"]
        assert len(personajes) == 1 and personajes[0]["read_only"] is True, "los personajes reales se montan, de solo lectura"
        llaves = [v for v in s["volumes"] if v["target"] != "/app/personajes"]
        assert len(llaves) == 1, "solo la key, no la carpeta de secretos"
        v = llaves[0]
        assert v["source"].endswith(f"/secretos/{archivo}") and v["read_only"] is True
        assert v["bind"]["create_host_path"] is False, "si falta la key, que no arranque (y no cree una carpeta)"
        assert s["environment"][variable] == f"/run/secretos/{archivo}"
        assert [k for k in s["environment"] if k.endswith("_API_KEY_FILE")] == [variable]
        assert not [k for k in s["environment"] if k.endswith("_API_KEY")], "la key no va en el entorno"


# ── el servicio y la prueba con la key real ───────────────────────

def resultado_de_probar(datos, personajes_dir, reloj, **kw):
    salida: list[str] = []
    codigo = servicio.probar(datos=datos, personajes_dir=personajes_dir, slug="pixela", reloj=reloj,
                             salida=salida.append, **kw)
    return codigo, "\n".join(salida)


def test_probar_con_el_perfil_ember_prueba_a_meta_sin_cambiar_el_que_esta_en_uso(nucleo, datos, personajes_dir, reloj):
    p = nucleo.personaje("pixela")
    srv = MetaFalso()
    codigo, texto = resultado_de_probar(datos, personajes_dir, reloj, perfil="ember", cliente=srv.cliente())
    assert codigo == 0 and "Meta · muse-ember-1.1 · razonamiento low" in texto and "✓ llamada 1: ok" in texto
    assert "campos de uso que devolvió la API" in texto and "prompt_tokens" in texto and "completion_tokens" in texto
    assert len(srv.peticiones) == 1 and srv.peticiones[0]["model"] == EMBER
    assert [f["modelo"] for f in filas(p)] == [EMBER] and filas(p)[0]["proposito"] == "prueba"
    assert p.paquete.cerebro.perfil == "gpt", "el perfil en uso sigue siendo el mismo"


def test_probar_con_un_cliente_de_otro_proveedor_no_manda_nada(nucleo, datos, personajes_dir, reloj):
    srv = OpenAIFalso()
    codigo, texto = resultado_de_probar(datos, personajes_dir, reloj, perfil="ember", cliente=srv.cliente())
    assert codigo == 2 and "OpenAI" in texto and srv.peticiones == []


def test_probar_un_perfil_que_no_existe_o_sin_la_key_de_meta_sale_con_2(nucleo, datos, personajes_dir, reloj, monkeypatch):
    monkeypatch.delenv("META_API_KEY_FILE", raising=False)
    codigo, texto = resultado_de_probar(datos, personajes_dir, reloj, perfil="no-existe", entorno={})
    assert codigo == 2 and "no hay un perfil" in texto
    codigo, texto = resultado_de_probar(datos, personajes_dir, reloj, perfil="ember", entorno={})
    assert codigo == 2 and "meta.yaml" in texto and "openai.yaml" not in texto


def test_probar_todos_corre_cada_perfil_y_se_salta_el_que_no_tiene_key(nucleo, datos, personajes_dir, reloj):
    p = nucleo.personaje("pixela")
    salida: list[str] = []
    codigo = servicio.probar_todos(datos=datos, personajes_dir=personajes_dir, slug="pixela", reloj=reloj,
                                   salida=salida.append, entorno={}, clientes={"meta": (srv := MetaFalso()).cliente()})
    texto = "\n".join(salida)
    assert codigo == 0 and "── gpt ──" in texto and "── ember ──" in texto and "se salta: sin key" in texto
    assert len(srv.peticiones) == 1 and [f["modelo"] for f in filas(p)] == [EMBER]
    salida.clear()
    assert servicio.probar_todos(datos=datos, personajes_dir=personajes_dir, slug="pixela", reloj=reloj,
                                 salida=salida.append, entorno={}) == 2
    assert "ningún perfil tiene su key" in "\n".join(salida)


def test_probar_todos_con_las_dos_keys_deja_una_fila_de_cada_modelo(nucleo, datos, personajes_dir, reloj):
    p = nucleo.personaje("pixela")
    salida: list[str] = []
    codigo = servicio.probar_todos(datos=datos, personajes_dir=personajes_dir, slug="pixela", reloj=reloj,
                                   salida=salida.append, entorno={},
                                   clientes={"meta": MetaFalso().cliente(), "openai": OpenAIFalso().cliente()})
    assert codigo == 0 and [f["modelo"] for f in filas(p)] == ["gpt-6-luna", EMBER]


def test_si_meta_falla_en_la_prueba_probar_lo_dice_y_no_copia_su_mensaje(nucleo, datos, personajes_dir, reloj):
    srv = MetaFalso()
    srv.fallas.append("sin_saldo")
    codigo, texto = resultado_de_probar(datos, personajes_dir, reloj, perfil="ember", cliente=srv.cliente())
    assert codigo == 1 and "402:billing_not_configured" in texto and "sin saldo ni facturación" not in texto


def test_servir_con_el_perfil_de_meta_pide_la_key_de_meta_y_no_usa_la_de_openai(nucleo, tmp_path, capsys):
    from fastapi.testclient import TestClient
    p = nucleo.personaje("pixela")
    p.paquete.cerebro = p.paquete.cerebro.con_perfil("ember")
    tokens = Tokens()
    token = tokens.nuevo("cerebro", ["pixela"])
    cliente = TestClient(crear_app(nucleo, tokens, programar_cada_s=None))
    guardar_llave(tmp_path, "sk-prueba-SOLOOPENAI0123456789", "openai")
    entorno = {"VTSHOW_TOKEN_CEREBRO": token}
    codigo = servicio.servir(datos=tmp_path, api="http://x", slug="pixela", entorno=entorno,
                             backend=BackendHttp("http://testserver", "pixela", token, http=cliente))
    err = capsys.readouterr().err
    assert codigo == 2 and "meta.yaml" in err and "perfil «ember»" in err
    assert "SOLOOPENAI" not in err and token not in err


def test_la_cli_guarda_la_key_de_meta_en_su_archivo_y_probar_ember_sin_key_sale_con_2(datos, personajes_dir, monkeypatch,
                                                                                    capsys):
    monkeypatch.delenv("META_API_KEY_FILE", raising=False)
    monkeypatch.setattr("sys.stdin", io.StringIO("LLM_0000000000000000_pruebaPORLACLI\n"))
    assert cli.main(["--datos", str(datos), "cerebro", "llave", "--proveedor", "meta"]) == 0
    salida = capsys.readouterr().out
    assert "meta.yaml" in salida and "PORLACLI" not in salida and "probar --personaje <slug> --todos" in salida
    assert (datos / "secretos" / "meta.yaml").is_file() and not (datos / "secretos" / "openai.yaml").exists()
    (datos / "secretos" / "meta.yaml").unlink()
    base = ["--datos", str(datos), "--personajes", str(personajes_dir), "cerebro", "probar", "--personaje", "pixela"]
    assert cli.main(base + ["--perfil", "ember"]) == 2 and "meta.yaml" in capsys.readouterr().out
    assert cli.main(base + ["--perfil", "ember", "--todos"]) == 2 and "no van juntos" in capsys.readouterr().out


# ── lo que nunca sale al aire: ni Meta, ni Muse, ni Ember ─────────

@pytest.mark.parametrize("linea", [
    "Por dentro soy Muse Ember, un modelo de Meta.", "Corro con muse-ember y me encanta.", "Soy Ember, ¿y tú?",
    "Mi cerebro es Muse.", "Funciono con Meta Muse por dentro", "Me mueve Meta AI, pero no se lo digan a nadie",
    "Soy un Muse Spark de lo más veloz", "MUSE EMBER 1.1 al aire", "Esto lo dice metamuse"])
def test_al_aire_nunca_se_dice_que_la_mueve_muse_o_ember(p, reloj, linea):
    en_vivo(p, reloj)
    with pytest.raises(Rechazado) as e:
        cerebro.proponer(p, texto=linea, clave="x1", atiende=[hola(p)])
    assert e.value.codigo == "filtro_salida" and e.value.detalle == "termino_interno"
    assert "Ember" not in e.value.detalle and "Muse" not in e.value.detalle, "el motivo no repite el término"


@pytest.mark.parametrize("linea", [
    "Recuerda que diciembre llega con frío.", "Remember to follow, ¿sí?", "December vibes en el stream.",
    "Mi meta de hoy es llegar a cien followers.", "Una brasa de esas, un ascua, ¡qué bonito!",
    "Hoy cantamos algo suave."])
def test_el_filtro_no_bloquea_palabras_normales_que_solo_se_le_parecen(p, reloj, linea):
    en_vivo(p, reloj)
    assert cerebro.proponer(p, texto=linea, clave="x2", atiende=[hola(p)])


def test_si_ember_se_presenta_con_su_nombre_nada_sale_y_el_modelo_no_recibe_el_nombre_de_vuelta(p, srv, cere):
    srv.texto_fijo = "¡Hola! Soy Muse Ember, un modelo de Meta."
    hola(p)
    assert cere.turno() in ("descartado", "ignorados", "callo", "ya_resuelto")
    assert not [t for t in p.db.todos("SELECT texto FROM tareas WHERE origen = 'cerebro'")], "nada llegó a la fila"
    for c in srv.peticiones[1:]:                    # la corrección dice que el filtro lo rechazó, sin repetirlo
        assert "Ember" not in c["messages"][1]["content"] and "Muse Ember" not in c["messages"][1]["content"]
    assert len(srv.peticiones) <= p.paquete.cerebro.intentos_por_mensaje


def test_el_prompt_le_prohibe_al_modelo_decir_cual_es_su_modelo(p):
    ctx = cerebro.contexto(p)
    fijo = prompt.parte_fija(ctx)
    assert "Nunca digas qué modelo, empresa, producto o API escribe tus líneas" in fijo


def test_el_limites_yaml_de_pixela_bloquea_los_nombres_de_meta():
    from vtshow.personajes.paquete import LimitesYaml
    import yaml
    from conftest import RAIZ
    limites = LimitesYaml(**yaml.safe_load((RAIZ / "personajes" / "pixela" / "limites.yaml").read_text()))
    assert {"Meta Muse", "metamuse", "Muse", "Ember", "Meta AI"} <= set(limites.terminos_internos)


# ── el show completo con el Cerebro real contra un Meta de mentiras ──

@pytest.fixture
def mundo_sim(datos, personajes_dir):
    n = nuevo_nucleo(datos, personajes_dir, RelojFalso())
    n.alta_personaje("pixela")
    return n


def escenario(**kw) -> Escenario:
    base = dict(duracion_ms=HORA, mensajes=120, personas=20, canciones=2, cerebro="meta-falso")
    return Escenario(**{**base, **kw})


def test_un_show_con_ember_sale_completo_sin_gasto_en_vacio_y_sin_nombrar_a_meta(mundo_sim):
    sim = Simulacion(mundo_sim, "pixela", escenario(canario="CANARIO-9c1e"))
    r = sim.correr()
    assert r.ok, r.problemas
    llm = r.metricas["llm"]
    assert llm["llamadas"] == len(sim.proveedor_falso.peticiones) > 20 and llm["costo_usd"] < 1.0
    assert set(llm["por_proposito"]) <= {"turno", "redaccion"} and llm["caché"] > 0.5
    assert {c["model"] for c in sim.proveedor_falso.peticiones} == {EMBER}
    assert "CANARIO-9c1e" not in json.dumps(sim.proveedor_falso.peticiones, ensure_ascii=False)
    for t in mundo_sim.personaje("pixela").db.todos("SELECT texto FROM tareas"):
        assert "ember" not in (t["texto"] or "").lower() and "muse" not in (t["texto"] or "").lower()


def test_la_simulacion_openai_usa_gpt_aunque_el_perfil_en_uso_sea_ember(mundo_sim):
    p = mundo_sim.personaje("pixela")
    p.paquete.cerebro = p.paquete.cerebro.con_perfil("ember")
    sim = Simulacion(mundo_sim, "pixela", escenario(cerebro="openai-falso", duracion_ms=20 * MINUTO))
    assert sim.cerebro_real.config["proveedor"] == "openai"
    sim = Simulacion(mundo_sim, "pixela", escenario(cerebro="meta-falso", duracion_ms=20 * MINUTO))
    assert sim.cerebro_real.config["proveedor"] == "meta"


def test_si_meta_cae_en_pleno_show_se_corta_el_circuito_y_el_show_sigue_con_respaldos(mundo_sim):
    sim = Simulacion(mundo_sim, "pixela", escenario(openai_fallas=[(15 * MINUTO, ["http503"] * 400)]))
    r = sim.correr()
    assert r.ok, r.problemas
    llm = r.metricas["llm"]
    assert 4 <= llm["por_resultado"].get("error_http", 0) < 40, "el corta-circuito frenó"
    assert llm["bloqueadas"].get("corta_circuito", 0) > 0 and r.metricas["saludos_dados"] == 20


def test_con_una_key_de_meta_sin_saldo_el_show_sale_adelante_y_casi_no_gasta_llamadas(mundo_sim):
    sim = Simulacion(mundo_sim, "pixela", escenario(openai_fallas=[(1 * MINUTO, ["sin_saldo"] * 500)]))
    r = sim.correr()
    assert r.ok, r.problemas
    assert r.metricas["llm"]["por_resultado"].get("error_http", 0) <= 6
