"""El Cerebro con OpenAI, contra un OpenAI de mentiras que exige el contrato de la API.

Lo que se prueba es lo que es nuestro: la petición HTTP y su salida estructurada, el prompt (la parte fija primero), el
gasto y sus topes, el corta-circuito, que nunca se llame en vacío (2026-12-14: 8,515 llamadas sin nada que decir) y
que la API key nunca salga de su archivo. Lo que no se puede probar sin la key real (que OpenAI hoy responda así) lo
confirma `vtshow cerebro probar`.
"""
import json
import math

import httpx
import pytest

from vtshow.adaptadores.openai_falso import LLAVE_DE_PRUEBA, OpenAIFalso
from vtshow.cerebro import prompt
from vtshow.cerebro.backend import BackendLocal
from vtshow.cerebro.esquema import esquema_redaccion, esquema_turno, estricto_valido
from vtshow.cerebro.guardia import CLAVE_ALARMA
from vtshow.cerebro.secretos import Llave
from vtshow.cerebro.trabajador import Cerebro
from vtshow.errores import InvarianteRota, Rechazado
from vtshow.nucleo import cerebro, comandos, consumo
from vtshow.nucleo.eventos import Evento, procesar
from vtshow.reloj import DIA, HORA, MINUTO, SEGUNDO

from conftest import chat, en_vivo, nuevo_nucleo, pasar_gracia, poner_secretos

NOMBRE_REAL = "Anastasio Quirarte"


@pytest.fixture
def srv() -> OpenAIFalso:
    return OpenAIFalso()


@pytest.fixture
def cere(p, srv, reloj) -> Cerebro:
    en_vivo(p, reloj)
    return Cerebro(BackendLocal(p), srv.cliente(), reloj, slug="pixela")


def hola(p, usuario="Pedrito", texto="hola Pixela, ¿cómo estás hoy?") -> int:
    return chat(p, usuario, texto)["interaccion_id"]


def filas(p) -> list[dict]:
    return [dict(f) for f in p.db.todos("SELECT * FROM consumo_llm ORDER BY id")]


def alarmas(p) -> list[dict]:
    return [dict(f) for f in p.db.todos("SELECT * FROM alarmas WHERE resuelta_en IS NULL ORDER BY id")]


def dichas_por_el_cerebro(p) -> list[str]:
    return [t["texto"] for t in p.db.todos("SELECT texto FROM tareas WHERE origen = 'cerebro' ORDER BY id")]


def ciclos(cere, reloj, n, cada_ms=3 * SEGUNDO):
    """Corre n ciclos del Cerebro, como cada `poll_s`, y regresa lo que pasó en cada uno."""
    salida = []
    for _ in range(n):
        salida.append(cere.turno())
        reloj.avanzar(cada_ms)
    return salida


# ── la petición: el contrato con la API ───────────────────────────

def test_la_peticion_cumple_el_contrato_de_la_api_de_respuestas(p, srv, cere):
    hola(p)
    assert cere.turno() == "hablo"
    c = srv.peticiones[0]
    assert c["model"] == "gpt-6-luna" and c["store"] is False and c["max_output_tokens"] == 500
    assert [m["role"] for m in c["input"]] == ["developer", "user"]
    formato = c["text"]["format"]
    assert formato["type"] == "json_schema" and formato["strict"] is True and formato["name"] == "turno_del_cerebro"
    assert c["reasoning"] == {"effort": "low"} and c["prompt_cache_key"] == "vtshow-pixela" and "temperature" not in c
    assert srv.cabeceras[0]["authorization"] == f"Bearer {LLAVE_DE_PRUEBA}"


def test_temperatura_y_razonamiento_solo_viajan_si_el_personaje_los_pide(p, srv, reloj):
    en_vivo(p, reloj)
    p.paquete.cerebro.temperatura, p.paquete.cerebro.razonamiento = 0.7, None
    c = Cerebro(BackendLocal(p), srv.cliente(), reloj, slug="pixela")
    hola(p)
    c.turno()
    assert srv.peticiones[0]["temperature"] == 0.7 and "reasoning" not in srv.peticiones[0]


def test_un_cerebro_sin_precio_para_su_modelo_no_arranca(personajes_dir):
    import yaml
    from vtshow.personajes import validar
    ruta = personajes_dir / "pixela" / "cerebro.yaml"
    d = yaml.safe_load(ruta.read_text())
    d["perfil"] = None                      # sin perfil manda el modelo de arriba
    d["modelo"] = "gpt-sin-precio"
    ruta.write_text(yaml.safe_dump(d, allow_unicode=True))
    assert any("sin precio" in x or "no tiene precio" in x for x in validar(personajes_dir / "pixela"))
    d = yaml.safe_load(ruta.read_text())    # y con perfil, el del perfil
    d["perfil"], d["modelo"] = "gpt", "gpt-6-luna"
    d["perfiles"]["gpt"]["modelo"] = "gpt-sin-precio"
    ruta.write_text(yaml.safe_dump(d, allow_unicode=True))
    assert any("sin precio" in x or "no tiene precio" in x for x in validar(personajes_dir / "pixela"))


def test_el_contrato_estricto_se_cumple_y_su_prueba_detecta_cuando_no():
    assert estricto_valido(esquema_turno(["neutral", "feliz"], ["instagram"])) == []
    assert estricto_valido(esquema_redaccion()) == []
    roto = esquema_turno(["neutral"], [])
    roto["required"].remove("enlace")
    assert any("required" in x for x in estricto_valido(roto))
    roto = esquema_turno(["neutral"], [])
    del roto["additionalProperties"]
    assert any("additionalProperties" in x for x in estricto_valido(roto))
    roto = esquema_turno(["neutral"], [])
    roto["properties"]["emocion"]["enum"].remove(None)
    assert any("null" in x for x in estricto_valido(roto))


def test_el_servidor_falso_rechaza_lo_que_la_api_real_rechazaria(srv):
    http = httpx.Client(transport=srv.transporte(), base_url="https://api.openai.com/v1",
                        headers={"Authorization": f"Bearer {LLAVE_DE_PRUEBA}"})
    base = {"model": "gpt-6-luna", "input": [{"role": "developer", "content": "a"}, {"role": "user", "content": "b"}],
            "text": {"format": {"type": "json_schema", "name": "x", "strict": True, "schema": esquema_redaccion()}},
            "max_output_tokens": 50, "store": False}
    for cambio in ({"store": True}, {"model": "gpt-9"}, {"max_output_tokens": None},
                   {"text": {"format": {"type": "json_object"}}}):
        r = http.post("/responses", json={**base, **cambio})
        assert r.status_code == 400, cambio
    sin_llave = httpx.Client(transport=srv.transporte(), base_url="https://api.openai.com/v1")
    assert sin_llave.post("/responses", json=base).status_code == 401


# ── el prompt: lo fijo primero ────────────────────────────────────

def test_la_parte_fija_es_la_misma_en_cada_llamada_sea_turno_o_redaccion(p, srv, cere, reloj):
    hola(p, "Pedrito", "hola Pixela")
    cere.turno()
    reloj.avanzar(2 * MINUTO)
    procesar(p, Evento("twitch", "sub", "sub-1", "tw-u9", "Lupita"))
    hola(p, "Otra", "¿qué tal el stream de hoy, qué canción sigue?")
    cere.redactar_pendientes()
    cere.turno()
    fijos = [c["input"][0]["content"] for c in srv.peticiones]
    assert len(fijos) >= 3 and len(set(fijos)) == 1, "un solo carácter distinto al principio tira la caché de todo"
    tipos = {c["input"][1]["content"].split("\n")[0] for c in srv.peticiones}
    assert tipos == {"LLAMADA: turno", "LLAMADA: redaccion"}


def test_la_prueba_de_la_parte_fija_detecta_un_prompt_que_cambia_con_el_reloj(p, reloj):
    en_vivo(p, reloj)

    def estable(armar):
        a = armar(cerebro.contexto(p))
        reloj.avanzar(5 * MINUTO)
        hola(p, "Alguien", f"mensaje nuevo {reloj.ahora()}")
        return a == armar(cerebro.contexto(p))

    assert estable(prompt.parte_fija)
    assert not estable(lambda c: f"minuto {c['sesion']['minutos']}\n" + prompt.parte_fija(c)), "el control negativo"


def test_la_biblia_va_en_orden_de_autoridad_y_solo_en_la_parte_fija(p, srv, cere):
    hola(p)
    cere.turno()
    fijo, variable = (m["content"] for m in srv.peticiones[0]["input"])
    capas = p.paquete.biblia.capas_fijas
    posiciones = [fijo.index(texto.strip()[:80]) for _, texto in capas]
    assert posiciones == sorted(posiciones) and len(capas) >= 2, "la de más arriba manda y va primero"
    assert all(texto.strip()[:80] not in variable for _, texto in capas)
    assert "Pedrito" in variable and "Pedrito" not in fijo


def test_la_segunda_llamada_aprovecha_la_cache_y_cuesta_menos(p, srv, cere, reloj):
    hola(p, "Uno", "hola Pixela, ¿cómo vas?")
    cere.turno()
    reloj.avanzar(5 * SEGUNDO)
    procesar(p, Evento("twitch", "sub", "sub-1", "tw-u9", "Lupita"))
    cere.redactar_pendientes()
    a, b = filas(p)[:2]
    assert a["cacheados_tokens"] == 0 and b["cacheados_tokens"] > 0.8 * b["entrada_tokens"]
    assert b["costo_microusd"] < a["costo_microusd"] / 2


def test_el_prompt_estima_de_mas_nunca_de_menos(p, srv, cere):
    hola(p)
    cere.turno()
    c = srv.peticiones[0]
    estimado = prompt.tokens_estimados(c["input"][0]["content"], c["input"][1]["content"])
    assert estimado >= filas(p)[0]["entrada_tokens"], "el tope de tokens y la cota de costo dependen de esto"


def test_un_prompt_que_no_cabe_ni_recortado_no_se_manda_y_avisa_una_sola_vez(p, srv, cere, reloj):
    cere.config["presupuesto"]["tokens_entrada_max"] = 500
    hola(p)
    assert ciclos(cere, reloj, 3)[0] == "descartado"
    assert srv.peticiones == []
    avisos = [a for a in alarmas(p) if "no cabe" in a["mensaje"]]
    assert len(avisos) == 1 and avisos[0]["mensaje"].startswith("El prompt del Cerebro")


def test_una_redaccion_que_no_cabe_en_el_tope_de_tokens_tampoco_se_manda(p, srv, cere, reloj, mundo):
    cere.config["presupuesto"]["tokens_entrada_max"] = 500
    procesar(p, Evento("twitch", "sub", "sub-1", "tw-u9", "Pedrito"))
    assert cere.redactar_pendientes() == 0 and srv.peticiones == [], "ni una petición: ya sería gasto"
    assert set(cere.llamador.bloqueadas) == {"prompt_demasiado_grande"}, "se frenó por el tope de tokens y por nada más"
    pasar_gracia(p, reloj)
    mundo.vaciar()
    assert any("Pedrito" in a.texto for a in mundo.voz.registro), "y la voz usó el respaldo: nunca silencio"


def test_si_el_prompt_pasa_del_tope_se_recorta_primero_lo_menos_importante(p, reloj):
    en_vivo(p, reloj)
    ctx = cerebro.contexto(p)
    ctx["recuerdos"] = [{"para": [1], "motivo": "recuerdo", "fecha": "2026-01-01", "titulo": "t", "texto": "x" * 3000}]
    ctx["mensajes"] = [{"id": i, "nombre": f"u{i}", "texto": "hola " * 20} for i in range(1, 11)]
    trabajo = prompt.Trabajo("mensajes", mensaje_ids=tuple(range(1, 11)))
    completo = prompt.parte_variable_turno(ctx, trabajo)
    fijo = prompt.parte_fija(ctx)
    tope = prompt.tokens_estimados(fijo, completo) - 500
    recortado = prompt.turno_que_cabe(ctx, trabajo, None, fijo, tope)
    assert "recuerdos" not in recortado and "u10" in recortado, "primero los recuerdos, luego el resto"
    with pytest.raises(prompt.PromptDemasiado):
        prompt.turno_que_cabe(ctx, trabajo, None, fijo, 100)


# ── la salida estructurada ────────────────────────────────────────

@pytest.mark.parametrize("falla, resultado", [("json_malo", "json_invalido"), ("refusal", "rechazo_del_modelo"),
                                              ("incompleto", "incompleto"), ("sin_texto", "json_invalido")])
def test_una_salida_inservible_se_anota_y_los_mensajes_no_se_quedan_atorados(p, srv, cere, reloj, falla, resultado):
    iid = hola(p)
    srv.fallas.extend([falla, falla])
    assert cere.turno() == "ignorados"
    assert [f["resultado"] for f in filas(p)] == [resultado, resultado], "cada intento gasta y se anota"
    assert p.db.valor("SELECT estado_atencion FROM interacciones WHERE id = ?", (iid,)) == "ignorado"
    assert dichas_por_el_cerebro(p) == []
    assert ciclos(cere, reloj, 10) == ["sin_trabajo"] * 10 and len(srv.peticiones) == 2


def test_una_salida_inservible_a_la_primera_y_buena_a_la_segunda_si_se_dice(p, srv, cere):
    hola(p)
    srv.fallas.append("json_malo")
    assert cere.turno() == "hablo"
    assert [f["resultado"] for f in filas(p)] == ["json_invalido", "ok"] and len(dichas_por_el_cerebro(p)) == 1


def test_si_el_nucleo_rechaza_la_linea_se_pide_otra_con_la_razon_y_luego_se_suelta(p, srv, cere):
    iid = hola(p)
    srv.texto_fijo = "ja " * 120            # 360 caracteres: más que el largo máximo de una línea
    assert cere.turno() == "ignorados"
    corte = json.loads(srv.peticiones[1]["input"][1]["content"].split("\n", 1)[1])
    assert corte["correccion"]["rechazo"] == "larga" and corte["correccion"]["tu_texto"].startswith("ja ja")
    assert len(srv.peticiones) == 2 and p.db.valor(
        "SELECT estado_atencion FROM interacciones WHERE id = ?", (iid,)) == "ignorado"
    assert cere.metricas["rechazo:larga"] == 2


def test_lo_que_el_filtro_bloquea_no_se_le_devuelve_al_modelo(datos, personajes_dir, reloj, srv):
    poner_secretos(datos, "pixela", {"terminos_protegidos": [NOMBRE_REAL]})
    n = nuevo_nucleo(datos, personajes_dir, reloj)
    n.alta_personaje("pixela")
    p = n.personaje("pixela")
    en_vivo(p, reloj)
    hola(p)
    srv.texto_fijo = f"claro que sí, dice {NOMBRE_REAL}"
    c = Cerebro(BackendLocal(p), srv.cliente(), reloj, slug="pixela")
    assert c.turno() == "ignorados"
    segunda = srv.peticiones[1]["input"][1]["content"]
    assert '"rechazo":"filtro_salida"' in segunda and NOMBRE_REAL not in segunda and "tu_texto" not in segunda
    assert dichas_por_el_cerebro(p) == []


def test_el_modelo_que_se_calla_deja_los_mensajes_donde_estan_y_no_vuelve_a_gastar(p, srv, cere, reloj):
    srv.siempre_callar = True
    hola(p, "Uno", "hola Pixela, ¿qué tal va el stream?")
    assert cere.turno() == "callo"
    assert ciclos(cere, reloj, 50) == ["ya_resuelto"] * 50 and len(srv.peticiones) == 1
    hola(p, "Dos", "¿y de qué hablamos ahora?")
    assert cere.turno() == "callo" and len(srv.peticiones) == 2, "un mensaje nuevo sí cambia el trabajo"


def test_el_modelo_decide_ignorar_algunos_mensajes(p, srv, cere):
    a, b = hola(p, "Uno", "hola Pixela"), hola(p, "Dos", "spam spam spam")
    original = srv._decidir

    def decidir(variable, formato):
        return {**original(variable, formato), "ignora": [b], "atiende": [a]}
    srv._decidir = decidir
    cere.turno()
    estado = lambda i: p.db.valor("SELECT estado_atencion FROM interacciones WHERE id = ?", (i,))   # noqa: E731
    assert estado(a) == "leido" and estado(b) == "ignorado"


def test_un_id_inventado_por_el_modelo_no_llega_al_nucleo(p, srv, cere):
    a = hola(p)
    original = srv._decidir
    srv._decidir = lambda variable, formato: {**original(variable, formato), "atiende": [a, 99999], "ignora": [88888]}
    assert cere.turno() == "hablo" and cere.metricas.get("rechazo:fuente_invalida", 0) == 0


# ── el gasto ──────────────────────────────────────────────────────

def test_cada_llamada_deja_su_fila_con_el_costo_que_calcula_el_nucleo(p, srv, cere, reloj):
    hola(p, "Uno", "hola Pixela, ¿cómo vas?")
    cere.turno()
    reloj.avanzar(5 * SEGUNDO)
    procesar(p, Evento("twitch", "sub", "sub-1", "tw-u9", "Lupita"))
    cere.redactar_pendientes()
    rows = filas(p)
    assert len(rows) >= 3 and rows[0]["cacheados_tokens"] == 0 and rows[-1]["cacheados_tokens"] > 0, \
        "hace falta ver las dos ramas de la cuenta: sin caché y con caché"
    assert all(f["escritos_tokens"] > 0 for f in rows), "y la tercera: lo que se escribe en la caché, que se cobra aparte"
    precio = p.paquete.cerebro.precio
    for f in rows:
        normal = f["entrada_tokens"] - f["cacheados_tokens"] - f["escritos_tokens"]
        esperado = math.ceil(normal * precio.entrada + f["cacheados_tokens"] * precio.cacheada
                             + f["escritos_tokens"] * precio.escritura + f["salida_tokens"] * precio.salida)
        assert f["costo_microusd"] == esperado > 0 and f["modelo"] == "gpt-6-luna"
    assert {f["proposito"] for f in rows} == {"turno", "redaccion"}


def test_escribir_en_la_cache_cuesta_mas_que_la_entrada_normal_y_la_cuenta_lo_sabe(p, srv, cere):
    """#36: la API real (gpt-6-luna) cobra lo que ESCRIBE en la caché del prompt a 1.25× la entrada; contarlo como entrada
    normal subestimaba el gasto contra los topes. El Núcleo lo suma aparte, con lo que la API reporta en
    `input_tokens_details.cache_write_tokens`."""
    hola(p)
    cere.turno()
    [f] = filas(p)
    precio = p.paquete.cerebro.precio
    assert precio.escritura == pytest.approx(0.125) and f["escritos_tokens"] > 0
    como_entrada_normal = math.ceil((f["entrada_tokens"] - f["cacheados_tokens"]) * precio.entrada
                                    + f["cacheados_tokens"] * precio.cacheada + f["salida_tokens"] * precio.salida)
    assert f["costo_microusd"] > como_entrada_normal
    de_mas = f["escritos_tokens"] * (precio.escritura - precio.entrada)         # lo que subestimaba contarlas como entrada normal
    assert abs(f["costo_microusd"] - como_entrada_normal - de_mas) <= 1, "la diferencia es el 25 % de lo escrito (±1 por el redondeo)"


def test_el_costo_con_escrituras_de_cache_con_los_numeros_de_la_documentacion_de_openai():
    """El ejemplo de la guía de caché de OpenAI (2026-12-22): 15 000 de entrada = 12 000 leídos + 3 000 escritos."""
    from vtshow.personajes.paquete import Precio
    precio = Precio(entrada=0.10, cacheada=0.01, escritura=0.125, salida=0.50)
    assert consumo.costo_microusd(precio, entrada=15000, cacheados=12000, escritos=3000, salida=100) == 120 + 375 + 50
    assert consumo.costo_microusd(precio, entrada=10000, cacheados=2000, escritos=3000, salida=100) == 500 + 20 + 375 + 50
    with pytest.raises(ValueError):
        consumo.costo_microusd(precio, entrada=1000, cacheados=600, escritos=500, salida=0)    # juntos pasan de la entrada
    # el peor caso de una llamada: toda la entrada escrita, a lo que cuesta escribir
    assert consumo.cota_de_costo(precio, entrada_estimada=1000, salida_maxima=500) == 125 + 250
    assert consumo.cota_de_costo(precio, entrada_estimada=1000, salida_maxima=500) \
        >= consumo.costo_microusd(precio, entrada=1000, cacheados=0, escritos=1000, salida=500)


def test_un_precio_sin_escritura_vale_1_25_veces_la_entrada_para_no_subestimar():
    from vtshow.personajes.paquete import Precio
    assert Precio(entrada=0.10, cacheada=0.01, salida=0.50).escritura == pytest.approx(0.125)
    assert Precio(entrada=0.10, cacheada=0.01, escritura=0.10, salida=0.50).escritura == 0.10, "lo que diga el yaml manda"


def test_el_cliente_lee_los_escritos_con_la_forma_de_la_api_real():
    """Los nombres son los que devolvió la API real el 17 dic (`input_tokens_details.cache_write_tokens`…); los números son los
    del ejemplo de la documentación de OpenAI, no de una llamada."""
    from vtshow.cerebro.cliente_openai import ClienteOpenAI
    cuerpo = {"status": "completed",
              "output": [{"type": "message", "content": [{"type": "output_text", "text": "{}"}]}],
              "usage": {"input_tokens": 15000,
                        "input_tokens_details": {"cached_tokens": 12000, "cache_write_tokens": 3000,
                                                 "cache_write_tokens_details": {"30m": 3000}},
                        "output_tokens": 100, "output_tokens_details": {"reasoning_tokens": 40}, "total_tokens": 15100}}
    r = ClienteOpenAI.__new__(ClienteOpenAI)._entender(cuerpo, 200)
    assert (r.entrada, r.cacheados, r.escritos, r.salida) == (15000, 12000, 3000, 100)
    assert "input_tokens_details.cache_write_tokens_details.30m" in r.extra["campos_de_uso"]
    assert r.extra["conteos_de_uso"]["cache_write_tokens"] == 3000
    cuerpo["usage"]["input_tokens_details"].update(cached_tokens=14000, cache_write_tokens=9000)      # de más: nunca más que la entrada
    r = ClienteOpenAI.__new__(ClienteOpenAI)._entender(cuerpo, 200)
    assert r.cacheados == 14000 and r.escritos == 1000 and r.cacheados + r.escritos <= r.entrada


def test_el_libro_y_la_api_aceptan_escritos_y_rechazan_que_pasen_de_la_entrada(p):
    fila = dict(proposito="turno", modelo="gpt-6-luna", resultado="ok", entrada=1000, cacheados=200, escritos=300, salida=10)
    r = consumo.registrar(p, **fila)
    assert r["costo_microusd"] == math.ceil(500 * 0.10 + 200 * 0.01 + 300 * 0.125 + 10 * 0.50)
    assert p.db.valor("SELECT escritos_tokens FROM consumo_llm WHERE id = ?", (r["id"],)) == 300
    with pytest.raises(Rechazado):
        consumo.registrar(p, **{**fila, "cacheados": 800, "escritos": 300})
    with pytest.raises(Rechazado):
        consumo.registrar(p, **{**fila, "escritos": -1})


def test_el_costo_nunca_se_subestima():
    from vtshow.personajes.paquete import Precio
    precio = Precio(entrada=0.10, cacheada=0.01, salida=0.50)
    assert consumo.costo_microusd(precio, entrada=1, cacheados=0, salida=0) == 1, "una fracción cuenta como entera"
    assert consumo.costo_microusd(precio, entrada=1000, cacheados=1000, salida=0) == 10
    assert consumo.cota_de_costo(precio, entrada_estimada=1000, salida_maxima=500) == 125 + 250, \
        "el peor caso es toda la entrada escrita en la caché, que cuesta 1.25× (#36)"


def test_un_intento_que_falla_tambien_queda_en_el_libro(p, srv, cere, reloj):
    hola(p)
    srv.fallas.extend(["http500", "timeout", "red"])
    ciclos(cere, reloj, 3)
    assert [(f["resultado"], f["http_estado"], f["costo_microusd"]) for f in filas(p)] == [
        ("error_http", 500, 0), ("error_red", None, 0), ("error_red", None, 0)]


def test_el_libro_solo_se_agrega(p, srv, cere):
    hola(p)
    cere.turno()
    with pytest.raises(Exception, match="solo se agrega"):
        p.db.ejecutar("UPDATE consumo_llm SET costo_microusd = 0")
    with pytest.raises(Exception, match="solo se agrega"):
        p.db.ejecutar("DELETE FROM consumo_llm")


@pytest.mark.parametrize("cambio, error", [({"modelo": "gpt-sin-precio"}, InvarianteRota),
                                           ({"cacheados": 10, "entrada": 5}, Rechazado),
                                           ({"salida": -1}, Rechazado), ({"resultado": "mágico"}, Rechazado),
                                           ({"proposito": "otro"}, Rechazado)])
def test_el_libro_rechaza_filas_que_no_cuadran(p, cambio, error):
    base = dict(proposito="turno", modelo="gpt-6-luna", resultado="ok", entrada=10, cacheados=0, salida=5)
    with pytest.raises(error):
        consumo.registrar(p, **{**base, **cambio})


def test_el_detalle_del_libro_nunca_trae_texto_de_la_respuesta_ni_del_prompt(p, srv, cere):
    hola(p, "Pedrito", "mi secreto es CANARIO-123")
    srv.fallas.append("http400")             # el de mentiras repite un pedazo de la petición en su mensaje de error
    cere.turno()
    (f,) = filas(p)
    assert f["detalle"] == "400:invalid_request_error" and "CANARIO" not in json.dumps(f) and "mala petición" not in f["detalle"]


# ── el presupuesto ────────────────────────────────────────────────

def mensajes_nuevos(p, reloj, n):
    for i in range(n):
        hola(p, f"Fan{i}", f"mensaje número {i}")


def test_con_el_tope_diario_alcanzado_no_se_hace_ninguna_llamada(p, srv, cere, reloj):
    consumo.registrar(p, proposito="turno", modelo="gpt-6-luna", resultado="ok", entrada=10_000_000, salida=0)
    hola(p)
    assert cere.turno() == "bloqueado:tope_diario" and srv.peticiones == []


def test_el_tope_mensual_manda_aunque_hoy_no_se_haya_gastado(p, srv, cere, reloj):
    p.paquete.cerebro.presupuesto.mensual_usd = 0.0001
    hola(p)
    assert cere.turno() == "bloqueado:tope_mensual" and srv.peticiones == []


def test_se_pregunta_con_lo_maximo_que_costaria_no_con_lo_que_costo_antes(p, srv, cere):
    p.paquete.cerebro.presupuesto.diario_usd = 0.0003          # cabe lo que cuesta una llamada, no su cota
    hola(p)
    assert cere.turno() == "bloqueado:tope_diario" and srv.peticiones == [], "ni siquiera la primera: podría pasarse"


def test_el_gasto_se_corta_justo_antes_de_pasarse_del_tope(p, srv, cere, reloj):
    p.paquete.cerebro.presupuesto.diario_usd = 0.001
    hechos = 0
    for i in range(12):
        hola(p, f"Fan{i}", f"mensaje {i}")
        r = cere.turno()
        if r == "hablo":
            hechos += 1
        # la línea pasa por la voz para que el siguiente turno pueda hablar
        p.db.ejecutar("UPDATE tareas SET estado = 'hecha' WHERE origen = 'cerebro' AND estado = 'pendiente'")
        reloj.avanzar(5 * SEGUNDO)
    total = sum(f["costo_microusd"] for f in filas(p))
    assert 0 < hechos < 12 and total <= 1000, f"{hechos} turnos, ${total / 1e6}"
    assert ciclos(cere, reloj, 3)[-1].startswith("bloqueado")


def test_el_ritmo_por_minuto_y_por_hora_frenan_aunque_sobre_presupuesto(p, srv, cere, reloj):
    cfg = p.paquete.cerebro.presupuesto
    for _ in range(cfg.llamadas_por_minuto):
        consumo.registrar(p, proposito="turno", modelo="gpt-6-luna", resultado="error_red")
    hola(p)
    assert cere.turno() == "bloqueado:ritmo_por_minuto" and srv.peticiones == []
    assert consumo.estado(p)["reintentar_en_ms"] == MINUTO
    reloj.avanzar(MINUTO + SEGUNDO)
    assert cere.turno() == "hablo"
    for _ in range(cfg.llamadas_por_hora):
        consumo.registrar(p, proposito="turno", modelo="gpt-6-luna", resultado="error_red")
        reloj.avanzar(5 * SEGUNDO)
    assert consumo.estado(p)["motivo"] == "ritmo_por_hora"


def test_otro_dia_vuelve_el_tope_diario_pero_el_mensual_no_se_borra(p, reloj):
    cfg = p.paquete.cerebro.presupuesto
    cfg.diario_usd, cfg.mensual_usd = 1.0, 1.5
    consumo.registrar(p, proposito="turno", modelo="gpt-6-luna", resultado="ok", entrada=10_000_000, salida=0)
    assert consumo.estado(p)["motivo"] == "tope_diario", "gastar justo el tope ya es no poder gastar más"
    reloj.avanzar(DIA)                                     # el reloj arranca a mitad de mes: sigue siendo el mismo mes
    e = consumo.estado(p)
    assert e["gastado_hoy_microusd"] == 0 and e["motivo"] is None and e["gastado_mes_microusd"] == 1_000_000
    assert consumo.estado(p, estimado_microusd=600_000)["motivo"] == "tope_mensual"
    reloj.avanzar(20 * DIA)                                # otro mes: ahora sí empieza de cero
    e = consumo.estado(p, estimado_microusd=600_000)
    assert e["gastado_mes_microusd"] == 0 and e["motivo"] is None


def test_reiniciar_el_cerebro_no_borra_lo_gastado(p, srv, reloj):
    en_vivo(p, reloj)
    consumo.registrar(p, proposito="turno", modelo="gpt-6-luna", resultado="ok", entrada=10_000_000, salida=0)
    hola(p)
    nuevo = Cerebro(BackendLocal(p), srv.cliente(), reloj, slug="pixela")      # un proceso nuevo: sin memoria propia
    assert nuevo.turno() == "bloqueado:tope_diario" and srv.peticiones == []


def test_el_manager_recibe_una_alarma_al_80_por_ciento_y_otra_critica_al_tope(p):
    tope = consumo.usd_a_micro(p.paquete.cerebro.presupuesto.diario_usd)
    consumo.registrar(p, proposito="turno", modelo="gpt-6-luna", resultado="ok", entrada=int(tope * 0.85 / 0.10), salida=0)
    avisos = [a for a in alarmas(p) if a["fuente"] == "presupuesto"]
    assert [a["severidad"] for a in avisos] == ["aviso"] and "lleva" in avisos[0]["mensaje"]
    consumo.registrar(p, proposito="turno", modelo="gpt-6-luna", resultado="ok", entrada=int(tope * 0.30 / 0.10), salida=0)
    consumo.registrar(p, proposito="turno", modelo="gpt-6-luna", resultado="ok", entrada=100, salida=0)
    avisos = [a for a in alarmas(p) if a["fuente"] == "presupuesto" and "diario" in a["mensaje"]]
    assert sorted(a["severidad"] for a in avisos) == ["aviso", "critica"], "una de cada una, sin duplicar"


def test_el_manager_puede_ver_el_gasto_del_dia_y_en_que_se_fue(p, srv, cere):
    hola(p)
    cere.turno()
    g = consumo.resumen(p)
    assert g["gastado_hoy_usd"] > 0 and g["precios_al"] == "2026-12-22"
    assert g["hoy"][0]["proposito"] == "turno" and g["hoy"][0]["llamadas"] == 1
    assert "Pedrito" not in json.dumps(g)


# ── nunca en vacío ────────────────────────────────────────────────

def test_cien_ciclos_sin_nada_que_decir_no_hacen_ninguna_llamada(p, srv, cere, reloj):
    assert ciclos(cere, reloj, 100) == ["sin_trabajo"] * 100
    assert srv.peticiones == [] and filas(p) == []


def test_fuera_del_show_en_pausa_o_con_una_linea_en_camino_no_se_llama(p, srv, reloj):
    sin_show = Cerebro(BackendLocal(p), srv.cliente(), reloj, slug="pixela")
    hola(p, "Antes", "hola Pixela, ¿ya empezó el show?")      # ni sesión abierta
    assert sin_show.turno() == "sin_trabajo"
    en_vivo(p, reloj)
    hola(p, "Pedrito", "hola Pixela, ¿cómo estás hoy?")
    comandos.pausar(p, {"que": "cerebro"}, 0)
    assert sin_show.turno() == "sin_trabajo" and srv.peticiones == []
    comandos.reanudar(p, {}, 0)
    assert sin_show.turno() == "hablo" and len(srv.peticiones) == 1
    hola(p, "Otra", "y otra cosa más, ¿qué sigue?")
    assert sin_show.turno() == "sin_trabajo" and len(srv.peticiones) == 1, "la voz es una: ya hay una línea suya en camino"


def test_con_tema_del_manager_y_chat_callado_a_lo_mas_una_llamada_cada_diez_minutos(p, srv, cere, reloj, mundo):
    comandos.poner_tema(p, {"tema": "las gallinas voladoras"}, 0)
    assert cere.turno() == "hablo"
    t0 = reloj.ahora()
    pasar_gracia(p, reloj)
    mundo.vaciar()
    assert ciclos(cere, reloj, 100, cada_ms=5 * SEGUNDO) == ["ya_resuelto"] * 100 and len(srv.peticiones) == 1
    reloj.avanzar(t0 + 10 * MINUTO - 1 - reloj.ahora())
    assert cere.turno() == "ya_resuelto", "diez minutos desde la última vez, no desde que cambia una cubeta del reloj"
    reloj.avanzar(1)
    assert cere.turno() == "hablo" and len(srv.peticiones) == 2
    (t1, t2) = [json.loads(c["input"][1]["content"].split("\n", 1)[1])["trabajo"] for c in srv.peticiones]
    assert t1["tipo"] == t2["tipo"] == "tema"


def test_las_continuaciones_son_las_que_permite_el_modo_del_chat_y_ni_una_mas(p, srv, cere, reloj, mundo):
    maximo = p.paquete.biblia.config.ritmo.continuaciones_maximas["tranquilo"]
    assert maximo >= 1
    hola(p)
    assert cere.turno() == "hablo"
    for _ in range(200):                                   # ~17 minutos con el chat callado
        pasar_gracia(p, reloj)
        mundo.vaciar()
        reloj.avanzar(5 * SEGUNDO)
        cere.turno()
    tipos = [json.loads(c["input"][1]["content"].split("\n", 1)[1])["trabajo"]["tipo"] for c in srv.peticiones]
    assert tipos == ["mensajes"] + ["continuar"] * maximo, "una por el mensaje y las continuaciones permitidas, no más"


def test_fallar_la_red_no_consume_los_intentos_del_mensaje(p, srv, cere, reloj):
    hola(p)
    srv.fallas.extend(["http500", "http500"])
    assert ciclos(cere, reloj, 2) == ["error", "error"]
    assert cere.turno() == "hablo", "los errores de red no gastaron sus dos intentos"


# ── el corta-circuito ─────────────────────────────────────────────

def test_cuatro_fallas_seguidas_abren_el_circuito_con_alarma_y_se_deja_de_insistir(p, srv, cere, reloj):
    hola(p)
    srv.fallas.extend(["http500"] * 4)
    assert ciclos(cere, reloj, 4, cada_ms=SEGUNDO) == ["error"] * 4
    assert len(srv.peticiones) == 4
    a = [x for x in alarmas(p) if x["fuente"] == "cerebro"]
    assert len(a) == 1 and a[0]["severidad"] == "critica" and "viene fallando" in a[0]["mensaje"]
    assert ciclos(cere, reloj, 20, cada_ms=SEGUNDO)[0] == "bloqueado:corta_circuito" and len(srv.peticiones) == 4


def test_pasada_la_pausa_se_prueba_con_una_llamada_y_si_sale_bien_el_circuito_se_cierra(p, srv, cere, reloj):
    hola(p)
    srv.fallas.extend(["http500"] * 4)
    ciclos(cere, reloj, 4, cada_ms=SEGUNDO)
    reloj.avanzar(61 * SEGUNDO)
    assert cere.turno() == "hablo" and len(srv.peticiones) == 5
    assert [x for x in alarmas(p) if x["fuente"] == "cerebro"] == [], "la alarma se resuelve sola al recuperarse"


def test_si_la_prueba_tras_la_pausa_falla_la_pausa_se_duplica(p, srv, cere, reloj):
    hola(p)
    srv.fallas.extend(["http500"] * 5)
    ciclos(cere, reloj, 4, cada_ms=SEGUNDO)
    reloj.avanzar(61 * SEGUNDO)
    assert cere.turno() == "error"
    reloj.avanzar(61 * SEGUNDO)
    assert cere.turno() == "bloqueado:corta_circuito", "ahora la pausa es de 120 s"
    reloj.avanzar(60 * SEGUNDO)
    assert cere.turno() == "hablo"


def test_un_exito_en_medio_reinicia_la_cuenta(p, srv, cere, reloj):
    srv.fallas.extend(["http500"] * 3 + [None] + ["http500"] * 3)
    for i in range(7):
        hola(p, f"Fan{i}", f"mensaje {i}")
        cere.turno()
        p.db.ejecutar("UPDATE tareas SET estado = 'hecha' WHERE origen = 'cerebro' AND estado = 'pendiente'")
        reloj.avanzar(SEGUNDO)
    assert not [x for x in alarmas(p) if x["fuente"] == "cerebro"] and cere.llamador.circuito.fallas == 3


@pytest.mark.parametrize("falla", ["http401", "sin_saldo"])
def test_una_key_mala_o_sin_saldo_abre_el_circuito_de_inmediato_y_por_mucho(p, srv, cere, reloj, falla):
    hola(p)
    srv.fallas.append(falla)
    assert cere.turno() == "error"
    a = [x for x in alarmas(p) if x["fuente"] == "cerebro"]
    assert len(a) == 1 and "rechazó" in a[0]["mensaje"] and "900 s" in a[0]["mensaje"]
    assert "sk-" not in a[0]["mensaje"] and LLAVE_DE_PRUEBA[:10] not in json.dumps(alarmas(p))
    reloj.avanzar(10 * MINUTO)
    assert cere.turno() == "bloqueado:corta_circuito" and len(srv.peticiones) == 1


def test_un_429_pasajero_no_es_fatal_pero_cuenta(p, srv, cere, reloj):
    hola(p)
    srv.fallas.append("http429")
    assert cere.turno() == "error" and not [x for x in alarmas(p) if x["fuente"] == "cerebro"]
    assert cere.llamador.circuito.fallas == 1


# ── la API key ────────────────────────────────────────────────────

def test_la_llave_no_se_deja_imprimir_ni_copiar_ni_serializar():
    import copy
    import pickle
    llave = Llave("sk-prueba-ABCDEFGHIJKLMNOP")
    for texto in (repr(llave), str(llave), f"{llave}", "%s %r" % (llave, llave), json.dumps({"k": str(llave)})):
        assert "ABCDEFGH" not in texto
    with pytest.raises(TypeError):
        pickle.dumps(llave)
    with pytest.raises(AttributeError):
        llave._valor = "otra"
    with pytest.raises(TypeError):
        copy.copy(llave)
    assert "ABCDEFGH" not in repr(vars(llave) if hasattr(llave, "__dict__") else {})


def test_la_llave_viaja_solo_en_la_cabecera_nunca_en_el_cuerpo(p, srv, cere):
    hola(p, "Pedrito", "hola Pixela, ¿qué cantas hoy?")
    cere.turno()
    assert len(srv.peticiones) == 1 and LLAVE_DE_PRUEBA not in json.dumps(srv.peticiones) and LLAVE_DE_PRUEBA in srv.cabeceras[0]["authorization"]


def test_con_una_key_mala_ni_los_logs_ni_el_libro_ni_las_alarmas_la_repiten(p, srv, reloj, caplog):
    en_vivo(p, reloj)
    mala = "sk-prueba-malisima-000000000"
    c = Cerebro(BackendLocal(p), srv.cliente(Llave(mala)), reloj, llave=Llave(mala), slug="pixela")
    hola(p)
    with caplog.at_level("DEBUG"):
        c.turno()
    volcado = json.dumps(filas(p)) + json.dumps(alarmas(p)) + caplog.text + json.dumps(dict(c.metricas))
    assert mala not in volcado and mala[:14] not in volcado and "Incorrect API key" not in volcado
    assert filas(p)[0]["detalle"] == "401:invalid_api_key"


def test_ocultar_tacha_la_key_conocida_y_cualquier_cosa_con_su_forma():
    from vtshow.cerebro.secretos import ocultar
    llave = Llave("clave-rara-sin-prefijo-123")
    assert ocultar("falló con clave-rara-sin-prefijo-123 y sk-proj-AAAAAAAAAAAAAAAA y sk-BBBBBBBBBB", llave) == \
        "falló con «key» y «key» y «key»"
    assert ocultar("sin nada raro", llave) == "sin nada raro"


def test_el_filtro_de_logs_tacha_la_key_aunque_llegue_por_un_camino_inesperado():
    import logging
    from vtshow.cerebro.secretos import FiltroDeLog
    llave = Llave("sk-prueba-ZZZZZZZZZZZZZZZZ")
    salida = []

    class Guardar(logging.Handler):
        def emit(self, registro):
            salida.append(registro.getMessage() + (registro.exc_text or ""))

    log = logging.getLogger("prueba.filtro")
    h = Guardar()
    h.addFilter(FiltroDeLog(llave))
    log.addHandler(h)
    log.setLevel("INFO")
    try:
        raise ValueError("la key era sk-prueba-ZZZZZZZZZZZZZZZZ")
    except ValueError:
        log.error("falló con %s", "sk-prueba-ZZZZZZZZZZZZZZZZ", exc_info=True)
    assert salida and all("ZZZZZZZZ" not in x for x in salida)


def test_leer_y_guardar_la_llave(tmp_path):
    import stat
    from vtshow.cerebro.secretos import SinLlave, cargar_llave, guardar_llave, ruta_de_llave
    with pytest.raises(SinLlave, match="openai.yaml"):
        cargar_llave(tmp_path, {})
    ruta = guardar_llave(tmp_path, "  sk-prueba-ABCDEFGHIJKLMNOP\n")
    assert ruta == tmp_path / "secretos" / "openai.yaml" and stat.S_IMODE(ruta.stat().st_mode) == 0o600
    assert cargar_llave(tmp_path, {}).valor() == "sk-prueba-ABCDEFGHIJKLMNOP"
    otra = tmp_path / "docker-secret"
    otra.write_text("sk-prueba-DESDEUNARCHIVO123456\n")
    assert ruta_de_llave(tmp_path, {"OPENAI_API_KEY_FILE": str(otra)}) == otra
    assert cargar_llave(tmp_path, {"OPENAI_API_KEY_FILE": str(otra)}).valor() == "sk-prueba-DESDEUNARCHIVO123456"
    for malo in ("", "dos palabras sk-xxx", "\n"):
        with pytest.raises(SinLlave) as e:
            guardar_llave(tmp_path, malo)
        assert "sk-xxx" not in str(e.value)


def test_un_archivo_de_llave_mal_formado_no_repite_su_contenido(tmp_path):
    from vtshow.cerebro.secretos import SinLlave, cargar_llave
    (tmp_path / "secretos").mkdir()
    (tmp_path / "secretos" / "openai.yaml").write_text("- sk-prueba-ENUNALISTA1234567\n- otra\n")
    with pytest.raises(SinLlave) as e:
        cargar_llave(tmp_path, {})
    assert "ENUNALISTA" not in str(e.value)


# (el escaneo del árbol, ahora con todos los formatos de secretos, vive en test_secretos_en_el_repo.py: #129)


def test_git_ignora_los_secretos_y_el_compose_no_pone_la_key_en_el_entorno():
    import subprocess
    from conftest import RAIZ
    if not (RAIZ / ".git").exists():
        pytest.skip("sin repositorio")
    r = subprocess.run(["git", "check-ignore", "datos/secretos/openai.yaml", "despliegue/.env"], cwd=RAIZ,
                       capture_output=True, text=True)
    assert set(r.stdout.split()) == {"datos/secretos/openai.yaml", "despliegue/.env"}
    compose = (RAIZ / "despliegue" / "compose.yaml").read_text()
    assert "OPENAI_API_KEY:" not in compose and "OPENAI_API_KEY=" not in compose, "la key va en un archivo, no en el entorno"


# ── redacciones ───────────────────────────────────────────────────

def test_las_redacciones_pendientes_se_escriben_con_el_nombre_que_piden(p, srv, cere, reloj, mundo):
    procesar(p, Evento("twitch", "sub", "sub-1", "tw-u9", "Pedrito"))     # abre dos: el saludo y la alerta de la sub
    assert cere.redactar_pendientes() == 2 and len(srv.peticiones) == 2
    asuntos = [json.loads(c["input"][1]["content"].split("\n", 1)[1])["redaccion"] for c in srv.peticiones]
    assert {c["text"]["format"]["name"] for c in srv.peticiones} == {"redaccion_del_cerebro"}
    assert {a["tipo"] for a in asuntos} == {"saludo", "sub"}
    assert all(a["debe_incluir"] == ["Pedrito"] and a["descripcion"] for a in asuntos)
    mundo.vaciar()
    assert any("Pedrito" in a.texto for a in mundo.voz.registro)
    assert cere.redactar_pendientes() == 0 and len(srv.peticiones) == 2, "ya no hay nada pendiente"


def test_sin_redacciones_pendientes_no_se_llama_ni_se_pide_el_contexto(p, srv, cere):
    cere.backend.contexto = lambda: pytest.fail("no había nada que escribir")
    assert cere.redactar_pendientes() == 0 and srv.peticiones == []


def test_si_el_modelo_olvida_el_nombre_se_le_corrige_una_vez_y_luego_suena_el_respaldo(p, srv, cere, reloj, mundo):
    procesar(p, Evento("twitch", "sub", "sub-1", "tw-u9", "Pedrito"))
    srv.redaccion_fija = "gracias por la sub, eres lo máximo"
    assert cere.redactar_pendientes() == 0
    assert len(srv.peticiones) == 4, "dos redacciones, cada una con su llamada y una sola corrección"
    cuerpos = [json.loads(c["input"][1]["content"].split("\n", 1)[1]) for c in srv.peticiones]
    assert [x.get("correccion", {}).get("rechazo") for x in cuerpos].count("falta_nombre") == 2
    assert cere.redactar_pendientes() == 0 and len(srv.peticiones) == 4, "no insiste: la voz usa el respaldo"
    pasar_gracia(p, reloj)
    mundo.vaciar()
    assert any("Pedrito" in a.texto for a in mundo.voz.registro), "el respaldo dice el nombre: nunca silencio"


def test_si_openai_cae_las_redacciones_no_hacen_un_ciclo_de_reintentos(p, srv, cere, reloj, mundo):
    procesar(p, Evento("twitch", "sub", "sub-1", "tw-u9", "Pedrito"))
    srv.fallas.extend(["http500"] * 10)
    assert cere.redactar_pendientes() == 0 and len(srv.peticiones) == 1, "un intento por ciclo, no un bucle"
    pasar_gracia(p, reloj)
    mundo.vaciar()
    assert any("Pedrito" in a.texto for a in mundo.voz.registro)


# ── mientras canta ────────────────────────────────────────────────

def test_mientras_canta_el_cerebro_contesta_por_texto_y_no_en_voz(p, srv, cere, reloj, mundo):
    from conftest import cancion_en_fila
    cancion_en_fila(p, reloj)
    pasar_gracia(p, reloj)
    visto = {}
    original = mundo.escena.canto_estado

    def estado(clave):
        e = original(clave)
        if e.get("cursor_ms", 0) > 30 * SEGUNDO and "r" not in visto:
            hola(p, "ana", "qué bonita canción!!")
            visto["r"] = cere.turno()
        return e

    mundo.escena.canto_estado = estado
    mundo.vaciar()
    assert visto["r"] == "texto"
    filas_chat = [dict(m) for m in p.db.todos("SELECT origen, texto FROM mensajes_chat WHERE origen = 'cerebro'")]
    assert filas_chat and all("ana" in m["texto"] for m in filas_chat)
    assert not [t for t in dichas_por_el_cerebro(p)], "cantando no habla encima"
    contexto = json.loads(srv.peticiones[0]["input"][1]["content"].split("\n", 1)[1])
    assert contexto["canto"]["como_responder"] == "por texto, en el chat"


# ── privacidad ────────────────────────────────────────────────────

def test_ni_un_dm_ni_un_termino_protegido_viajan_a_openai(datos, personajes_dir, reloj, srv):
    from vtshow.nucleo import memoria
    poner_secretos(datos, "pixela", {"terminos_protegidos": [NOMBRE_REAL]})
    n = nuevo_nucleo(datos, personajes_dir, reloj)
    n.alta_personaje("pixela")
    p = n.personaje("pixela")
    en_vivo(p, reloj)
    memoria.importar(p, f"## P — c\n\n### 2026-01-15 · Stream 1\n- {NOMBRE_REAL} probó los tamales de rajas con Rosalba.\n"
                        "- Un fan contó por DM un secreto CANARIO-DM de los tamales.\n", fuente="M.md")
    ident, _ = p.comunidad.identidad("instagram", "ig-1", "Rosalba")
    p.comunidad.registrar_interaccion(identidad_id=ident, red="instagram", mensaje_id="dm-1", tipo="dm",
                                      texto="CANARIO-DM por mensaje directo", registrada_por="muse")
    hola(p, "Rosalba", "¿te acuerdas de los tamales de rajas del stream?")
    c = Cerebro(BackendLocal(p), srv.cliente(), reloj, slug="pixela")
    assert c.turno() == "hablo"
    cuerpo = json.dumps(srv.peticiones, ensure_ascii=False)
    assert "CANARIO" not in cuerpo and NOMBRE_REAL not in cuerpo and "Quirarte" not in cuerpo
    assert "tamales de rajas" in cuerpo and "el manager" in cuerpo, "el recuerdo sí llega, ya sin el nombre real"
