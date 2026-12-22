"""Lo que rodea al Cerebro: sus rutas en la API (con alcance), `probar`, `guardar`, la CLI y el show completo simulado.

El Cerebro real habla con el Núcleo solo por la API y con el token «cerebro»; aquí se prueba que ese camino no deja
hacer más de lo debido, y que el show de dos horas contra el OpenAI de mentiras sale sin gasto en vacío.
"""
import json
import math
import stat

import pytest
from fastapi.testclient import TestClient

from vtshow import cli
from vtshow.adaptadores.openai_falso import LLAVE_DE_PRUEBA, OpenAIFalso
from vtshow.api.app import crear_app
from vtshow.api.auth import Tokens
from vtshow.cerebro import servicio
from vtshow.cerebro.backend import BackendHttp
from vtshow.cerebro.trabajador import Cerebro
from vtshow.nucleo import consumo, memoria
from vtshow.nucleo.app import Nucleo
from vtshow.reloj import HORA, MINUTO, RelojFalso
from vtshow.simulacion import Escenario, Simulacion

from conftest import chat, en_vivo, nuevo_nucleo, poner_secretos

CLIENTES = ["conductor", "ingesta", "cerebro", "cocina", "muse", "panel"]
NOMBRE_REAL = "Anastasio Quirarte"


@pytest.fixture
def api(nucleo):
    tokens = Tokens()
    t = {c: tokens.nuevo(c, ["pixela"]) for c in CLIENTES}
    t["cerebro_otra"] = tokens.nuevo("cerebro", ["otra"])
    return TestClient(crear_app(nucleo, tokens, programar_cada_s=None)), t


def h(token):
    return {"Authorization": f"Bearer {token}"}


P = "/v1/personajes/pixela"
FILA_OK = {"proposito": "turno", "modelo": "gpt-6-luna", "resultado": "ok",
           "entrada_tokens": 1000, "cacheados_tokens": 0, "salida_tokens": 100}


# ── la API: quién puede qué ───────────────────────────────────────

@pytest.mark.parametrize("metodo, ruta, cuerpo", [
    ("get", "/cerebro/config", None), ("get", "/presupuesto", None), ("post", "/consumo", FILA_OK),
    ("post", "/cerebro/alarmas", {"severidad": "aviso", "mensaje": "x"}),
    ("post", "/cerebro/alarmas/resolver", {"clave": "x"})])
def test_solo_el_cerebro_de_este_personaje_usa_las_rutas_del_cerebro(api, metodo, ruta, cuerpo):
    cliente, t = api
    llamar = lambda token: getattr(cliente, metodo)(P + ruta, headers=h(token) if token else {},   # noqa: E731
                                                    **({"json": cuerpo} if cuerpo else {}))
    assert llamar(None).status_code == 401
    for ajeno in [c for c in CLIENTES if c != "cerebro"] + ["cerebro_otra"]:
        assert llamar(t[ajeno]).status_code == 403, ajeno
    assert llamar(t["cerebro"]).status_code == 200


def test_el_gasto_lo_ve_el_manager_y_no_el_cerebro_ni_la_ingesta(api, p):
    cliente, t = api
    for quien in ("muse", "panel"):
        r = cliente.get(P + "/gasto", headers=h(t[quien]))
        assert r.status_code == 200 and r.json()["tope_diario_microusd"] > 0
    for quien in ("cerebro", "ingesta", "cocina", "conductor", "cerebro_otra"):
        assert cliente.get(P + "/gasto", headers=h(t[quien])).status_code == 403, quien


def test_el_servidor_calcula_el_costo_el_trabajador_no_lo_dicta(api, p):
    cliente, t = api
    r = cliente.post(P + "/consumo", headers=h(t["cerebro"]), json={**FILA_OK, "costo_microusd": 0})
    assert r.status_code == 200
    precio = p.paquete.cerebro.precio
    assert p.db.valor("SELECT costo_microusd FROM consumo_llm") == math.ceil(1000 * precio.entrada + 100 * precio.salida) == 150


@pytest.mark.parametrize("cambio, codigo", [({"modelo": "gpt-sin-precio"}, 409), ({"cacheados_tokens": 2000}, 422),
                                            ({"salida_tokens": -1}, 422), ({"resultado": "mágico"}, 422),
                                            ({"proposito": "otro"}, 422), ({"entrada_tokens": 9_000_000}, 422)])
def test_una_fila_de_gasto_que_no_cuadra_no_entra_al_libro(api, p, cambio, codigo):
    cliente, t = api
    r = cliente.post(P + "/consumo", headers=h(t["cerebro"]), json={**FILA_OK, **cambio})
    assert r.status_code == codigo, r.text
    assert p.db.valor("SELECT COUNT(*) FROM consumo_llm") == 0


def test_la_cota_de_costo_que_pregunta_el_cerebro_se_compara_con_el_tope(api, p):
    cliente, t = api
    chico = cliente.get(P + "/presupuesto?estimado_microusd=1000", headers=h(t["cerebro"])).json()
    assert chico["permitido"] is True and chico["motivo"] is None
    tope = chico["tope_diario_microusd"]
    grande = cliente.get(P + f"/presupuesto?estimado_microusd={tope}", headers=h(t["cerebro"])).json()
    assert grande["permitido"] is False and grande["motivo"] == "tope_diario"
    negativo = cliente.get(P + "/presupuesto?estimado_microusd=-999999999", headers=h(t["cerebro"])).json()
    assert negativo["permitido"] is True, "un estimado negativo no abre el presupuesto: se toma como cero"


def test_las_alarmas_del_cerebro_llevan_su_prefijo_no_se_duplican_y_nunca_traen_una_key(api, p):
    cliente, t = api
    cuerpo = {"severidad": "critica", "clave": "openai-corta-circuito",
              "mensaje": f"OpenAI rechazó la key {LLAVE_DE_PRUEBA} y sk-proj-AAAAAAAAAAAAAAAAAAAA"}
    for _ in range(3):
        assert cliente.post(P + "/cerebro/alarmas", headers=h(t["cerebro"]), json=cuerpo).status_code == 200
    assert p.db.valor("SELECT COUNT(*) FROM alarmas WHERE resuelta_en IS NULL") == 1, "con la misma clave no se duplica"
    (fila,) = [dict(x) for x in p.db.todos("SELECT * FROM alarmas WHERE resuelta_en IS NULL")]
    assert fila["clave"] == "cerebro-openai-corta-circuito" and fila["severidad"] == "critica"
    assert "sk-" not in fila["mensaje"] and LLAVE_DE_PRUEBA not in fila["mensaje"]
    cliente.post(P + "/cerebro/alarmas/resolver", headers=h(t["cerebro"]), json={"clave": "openai-corta-circuito"})
    assert p.db.valor("SELECT COUNT(*) FROM alarmas WHERE resuelta_en IS NULL") == 0


def test_el_cerebro_no_puede_resolver_alarmas_que_no_son_suyas(api, p):
    cliente, t = api
    p.salud.alarma("ingesta", "critica", "la ingesta cayó", clave="ingesta-caida")
    cliente.post(P + "/cerebro/alarmas/resolver", headers=h(t["cerebro"]), json={"clave": "ingesta-caida"})
    assert p.db.valor("SELECT COUNT(*) FROM alarmas WHERE resuelta_en IS NULL AND clave = 'ingesta-caida'") == 1


def test_la_config_que_ve_el_cerebro_trae_precios_y_topes_pero_ni_la_biblia_ni_secretos(datos, personajes_dir, reloj):
    poner_secretos(datos, "pixela", {"terminos_protegidos": [NOMBRE_REAL]})
    servicio.guardar(datos, entrada=lambda: LLAVE_DE_PRUEBA, salida=lambda _: None)
    n = nuevo_nucleo(datos, personajes_dir, reloj)
    n.alta_personaje("pixela")
    tokens = Tokens()
    token = tokens.nuevo("cerebro", ["pixela"])
    cliente = TestClient(crear_app(n, tokens, programar_cada_s=None))
    c = cliente.get(P + "/cerebro/config", headers=h(token)).json()
    assert c["modelo"] == "gpt-6-luna" and c["presupuesto"]["diario_usd"] > 0 and c["precios"][c["modelo"]]
    volcado = json.dumps(c, ensure_ascii=False)
    for secreto in (NOMBRE_REAL, "Quirarte", LLAVE_DE_PRUEBA, "sk-prueba"):
        assert secreto not in volcado, secreto
    capas = n.personaje("pixela").paquete.biblia.capas_fijas
    assert all(texto.strip()[:60] not in volcado for _, texto in capas), "la Biblia viaja por /contexto, no por la config"


def test_un_cerebro_por_http_hace_lo_mismo_que_uno_local_y_el_manager_ve_su_gasto(api, p, reloj):
    cliente, t = api
    en_vivo(p, reloj)
    srv = OpenAIFalso()
    c = Cerebro(BackendHttp("http://testserver", "pixela", t["cerebro"], http=cliente), srv.cliente(), reloj, slug="pixela")
    chat(p, "Pedrito", "hola Pixela, ¿qué tal el día de hoy?")
    assert c.turno() == "hablo" and len(srv.peticiones) == 1
    assert p.db.valor("SELECT COUNT(*) FROM consumo_llm WHERE resultado = 'ok'") == 1
    g = cliente.get(P + "/gasto", headers=h(t["muse"])).json()
    assert g["gastado_hoy_usd"] > 0 and "Pedrito" not in json.dumps(g)
    assert [x["texto"] for x in p.db.todos("SELECT texto FROM tareas WHERE origen = 'cerebro'")]


def test_con_el_token_malo_el_cerebro_por_http_no_hace_ninguna_llamada_a_openai(api, p, reloj):
    cliente, t = api
    en_vivo(p, reloj)
    srv = OpenAIFalso()
    with pytest.raises(Exception):
        Cerebro(BackendHttp("http://testserver", "pixela", t["ingesta"], http=cliente), srv.cliente(), reloj, slug="pixela")
    assert srv.peticiones == []


# ── probar, guardar y la CLI ──────────────────────────────────────

def probar(datos, personajes_dir, reloj, srv, **kw):
    salida: list[str] = []
    codigo = servicio.probar(datos=datos, personajes_dir=personajes_dir, slug="pixela", reloj=reloj,
                             cliente=srv.cliente(), salida=salida.append, **kw)
    return codigo, "\n".join(salida)


def test_probar_hace_una_llamada_de_verdad_chica_y_la_anota(nucleo, datos, personajes_dir, reloj):
    srv = OpenAIFalso()
    codigo, texto = probar(datos, personajes_dir, reloj, srv)
    assert codigo == 0 and len(srv.peticiones) == 1 and "✓ llamada 1" in texto and "gastado hoy" in texto
    p = nucleo.personaje("pixela")
    (fila,) = [dict(x) for x in p.db.todos("SELECT * FROM consumo_llm")]
    assert fila["proposito"] == "prueba" and fila["resultado"] == "ok" and fila["costo_microusd"] > 0
    assert LLAVE_DE_PRUEBA not in texto


def test_probar_completo_hace_dos_y_la_segunda_viene_de_cache(nucleo, datos, personajes_dir, reloj):
    srv = OpenAIFalso()
    codigo, texto = probar(datos, personajes_dir, reloj, srv, completo=True)
    assert codigo == 0 and len(srv.peticiones) == 2 and "llamada 2" in texto
    a, b = [dict(x) for x in nucleo.personaje("pixela").db.todos("SELECT * FROM consumo_llm ORDER BY id")]
    assert a["cacheados_tokens"] == 0 and b["cacheados_tokens"] > 0 and b["costo_microusd"] < a["costo_microusd"]


@pytest.mark.parametrize("falla, esperado", [("http401", "401"), ("sin_saldo", "429"), ("json_malo", "json_invalido")])
def test_si_la_prueba_falla_se_dice_por_que_y_no_se_filtra_la_key(nucleo, datos, personajes_dir, reloj, falla, esperado):
    srv = OpenAIFalso()
    srv.fallas.append(falla)
    codigo, texto = probar(datos, personajes_dir, reloj, srv)
    assert codigo == 1 and "✗ llamada 1" in texto and esperado in texto
    assert LLAVE_DE_PRUEBA not in texto and "Incorrect API key" not in texto


def test_probar_respeta_el_presupuesto_y_no_llama_si_ya_no_hay(nucleo, datos, personajes_dir, reloj):
    p = nucleo.personaje("pixela")
    consumo.registrar(p, proposito="turno", modelo="gpt-6-luna", resultado="ok", entrada=10_000_000, salida=0)
    srv = OpenAIFalso()
    codigo, texto = probar(datos, personajes_dir, reloj, srv)
    assert codigo == 1 and "tope_diario" in texto and srv.peticiones == []


def test_probar_sin_key_dice_donde_ponerla_y_no_llama(nucleo, datos, personajes_dir, reloj, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY_FILE", raising=False)
    salida: list[str] = []
    codigo = servicio.probar(datos=datos, personajes_dir=personajes_dir, slug="pixela", reloj=reloj,
                             salida=salida.append, entorno={})
    assert codigo == 2 and "openai.yaml" in salida[0]


def test_guardar_la_llave_no_la_repite_y_deja_el_archivo_privado(tmp_path):
    salida: list[str] = []
    codigo = servicio.guardar(tmp_path, entrada=lambda: "sk-prueba-GUARDADA0123456789\n", salida=salida.append)
    ruta = tmp_path / "secretos" / "openai.yaml"
    assert codigo == 0 and stat.S_IMODE(ruta.stat().st_mode) == 0o600 and str(ruta) in salida[0]
    assert "GUARDADA" not in " ".join(salida)
    salida.clear()
    assert servicio.guardar(tmp_path, entrada=lambda: "esto no es una key", salida=salida.append) == 2
    assert "esto no es" not in " ".join(salida) and "GUARDADA" in ruta.read_text(), "una entrada mala no pisa la buena"


def test_servir_sin_token_o_sin_llave_no_arranca_y_no_repite_nada_secreto(api, tmp_path, capsys):
    cliente, t = api
    de_este_token = lambda: BackendHttp("http://testserver", "pixela", t["cerebro"], http=cliente)   # noqa: E731
    # sin ninguna key no se pregunta ni al Núcleo: dice dónde ponerlas (las dos) y sale
    assert servicio.servir(datos=tmp_path, api="http://x", slug="pixela", entorno={}) == 2
    err = capsys.readouterr().err
    assert "openai.yaml" in err and "meta.yaml" in err
    # con una key pero sin token no hay forma de preguntarle al Núcleo con quién hablar
    servicio.guardar(tmp_path, entrada=lambda: "LLM_0000000000000000_pruebaSERVIR0123", salida=lambda _: None,
                     proveedor="meta")
    assert servicio.servir(datos=tmp_path, api="http://x", slug="pixela", entorno={}) == 2
    err = capsys.readouterr().err
    assert "VTSHOW_TOKEN_CEREBRO" in err and "SERVIR0123" not in err
    # el perfil en uso (gpt = OpenAI) no tiene su key aunque haya otra: dice cuál falta y no usa la que sí hay
    entorno = {"VTSHOW_TOKEN_CEREBRO": t["cerebro"]}
    assert servicio.servir(datos=tmp_path, api="http://x", slug="pixela", entorno=entorno, backend=de_este_token()) == 2
    err = capsys.readouterr().err
    assert "openai.yaml" in err and t["cerebro"] not in err and "SERVIR0123" not in err
    # el Núcleo no contesta: un error limpio, sin rastro del token
    assert servicio.servir(datos=tmp_path, api="http://127.0.0.1:9", slug="pixela", entorno=entorno) == 2
    err = capsys.readouterr().err
    assert "Núcleo" in err and t["cerebro"] not in err


MEMORIA_FALSA = f"""# Memoria de streams

## Streams

### 2026-11-20 · Stream de prueba
- {NOMBRE_REAL} cocinó tamales de rajas mientras Pixela cantaba.
- Un fan contó por DM un secreto de los tamales.
- Rosalba pidió una canción de ovejas eléctricas.

## Notas
- Esto es solo una nota que no es de ningún stream.
"""


def test_la_cli_importa_la_memoria_y_con_revisar_no_guarda_nada(nucleo, datos, personajes_dir, tmp_path, capsys):
    poner_secretos(datos, "pixela", {"terminos_protegidos": [NOMBRE_REAL]})
    archivo = tmp_path / "MEMORIA-FALSA.md"
    archivo.write_text(MEMORIA_FALSA, encoding="utf-8")
    base = ["--datos", str(datos), "--personajes", str(personajes_dir), "memoria", "importar", str(archivo),
            "--personaje", "pixela"]
    assert cli.main(base + ["--revisar"]) == 0
    salida = capsys.readouterr().out
    assert "no se guardó nada" in salida and NOMBRE_REAL not in salida and "tamales" not in salida
    p = nucleo.personaje("pixela")
    assert memoria.total(p) == 0
    assert cli.main(base) == 0
    salida = capsys.readouterr().out
    assert "Importado" in salida and NOMBRE_REAL not in salida and "tamales" not in salida
    assert memoria.total(p) > 0
    assert p.db.valor("SELECT COUNT(*) FROM memoria_fragmentos WHERE texto LIKE ?", (f"%{NOMBRE_REAL}%",)) == 0
    assert p.db.valor("SELECT COUNT(*) FROM memoria_fragmentos WHERE texto LIKE '%DM%'") == 0
    antes = memoria.total(p)
    assert cli.main(base) == 0 and memoria.total(p) == antes, "importar dos veces no duplica"


def test_la_cli_importar_con_errores_dice_que_paso_sin_traceback(nucleo, datos, personajes_dir, tmp_path, capsys):
    base = ["--datos", str(datos), "--personajes", str(personajes_dir), "memoria", "importar"]
    assert cli.main(base + [str(tmp_path / "no-existe.md"), "--personaje", "pixela"]) == 2
    archivo = tmp_path / "m.md"
    archivo.write_text(MEMORIA_FALSA, encoding="utf-8")
    assert cli.main(base + [str(archivo), "--personaje", "no-existe"]) == 2
    assert "✗" in capsys.readouterr().out


def test_la_cli_del_cerebro_pide_el_personaje_y_probar_sin_key_sale_con_2(datos, personajes_dir, monkeypatch, capsys):
    monkeypatch.delenv("OPENAI_API_KEY_FILE", raising=False)
    assert cli.main(["--datos", str(datos), "--personajes", str(personajes_dir), "cerebro", "probar"]) == 2
    assert "falta --personaje" in capsys.readouterr().out
    assert cli.main(["--datos", str(datos), "--personajes", str(personajes_dir), "cerebro", "probar",
                     "--personaje", "pixela"]) == 2
    assert "openai.yaml" in capsys.readouterr().out


# ── probar con preguntas: la memoria de streams en un turno de verdad ──

def con_memoria(nucleo):
    from test_memoria import memoria_falsa
    p = nucleo.personaje("pixela")
    memoria.importar(p, memoria_falsa(), fuente="MEMORIA-FALSA.md")
    return p


# (el fragmento de 2026-01-15 habla de una «prueba técnica»: quien pregunta no debe traerlo por llamarse «Prueba»)
PREGUNTAS = ["¿Te acuerdas de la receta de tamales de rajas?",          # huele a recuerdo y la memoria lo tiene
             "¿Te acuerdas de la ballena gigante de plastilina?",     # huele a recuerdo y la memoria NO lo tiene
             "hola, ¿qué tal vas?"]                                        # ni huele a recuerdo


def test_probar_con_preguntas_le_da_a_cada_una_sus_recuerdos_y_no_cuenta_cuales(nucleo, datos, personajes_dir, reloj):
    p = con_memoria(nucleo)
    srv = OpenAIFalso()
    codigo, texto = probar(datos, personajes_dir, reloj, srv, preguntas=PREGUNTAS)
    assert codigo == 0 and len(srv.peticiones) == 3
    cuerpos = [json.dumps(c, ensure_ascii=False) for c in srv.peticiones]
    assert "quería probarlos" in cuerpos[0] and "quería probarlos" not in cuerpos[1] + cuerpos[2]   # el recuerdo, no la pregunta
    linea1, linea2, linea3 = [l for l in texto.splitlines() if l.startswith("pregunta ")]
    assert "huele a recuerdo" in linea1 and "recuerdos que recibe: 0" not in linea1 and "2026-12-03" in linea1
    assert "huele a recuerdo" in linea2 and "NO huele" not in linea2 and "recuerdos que recibe: 0 de 3 fragmentos" in linea2
    assert "NO huele a recuerdo" in linea3 and "recuerdos que recibe: 0 de 3 fragmentos" in linea3
    for q in PREGUNTAS:                                   # lo preguntado y lo recordado nunca se imprimen
        assert q not in texto
    assert "tamales" not in texto and "rajas" not in texto and "Rosalba" not in texto
    filas = [dict(x) for x in p.db.todos("SELECT * FROM consumo_llm ORDER BY id")]
    assert [x["proposito"] for x in filas] == ["prueba"] * 3 and all(x["resultado"] == "ok" for x in filas)


def test_probar_con_preguntas_sin_memoria_importada_dice_0_de_0(nucleo, datos, personajes_dir, reloj):
    srv = OpenAIFalso()
    codigo, texto = probar(datos, personajes_dir, reloj, srv, preguntas=PREGUNTAS[:1])
    assert codigo == 0 and len(srv.peticiones) == 1 and "recuerdos que recibe: 0 de 0 fragmentos" in texto


def test_probar_con_preguntas_no_hace_la_segunda_llamada_de_completo(nucleo, datos, personajes_dir, reloj):
    srv = OpenAIFalso()
    codigo, texto = probar(datos, personajes_dir, reloj, srv, preguntas=PREGUNTAS[:2], completo=True)
    assert codigo == 0 and len(srv.peticiones) == 2 and "la segunda llamada" not in texto


def test_la_cli_de_preguntas_se_niega_si_no_cuadra(datos, personajes_dir, capsys):
    base = ["--datos", str(datos), "--personajes", str(personajes_dir), "cerebro", "probar", "--personaje", "pixela"]
    for extra in (["--completo"], ["--todos"]):
        assert cli.main(base + ["--pregunta", "¿te acuerdas?"] + extra) == 2
        assert "no va con --todos ni --completo" in capsys.readouterr().out
    assert cli.main(base + ["--pregunta", "   "]) == 2
    assert "está vacía" in capsys.readouterr().out
    assert cli.main(["--datos", str(datos), "--personajes", str(personajes_dir), "cerebro", "llave",
                     "--pregunta", "x"]) == 2


# ── el show completo, con el Cerebro real contra un OpenAI de mentiras ──

@pytest.fixture
def mundo_sim(datos, personajes_dir):
    n = nuevo_nucleo(datos, personajes_dir, RelojFalso())
    n.alta_personaje("pixela")
    return n


def escenario(**kw) -> Escenario:
    base = dict(duracion_ms=HORA, mensajes=120, personas=20, canciones=2, cerebro="openai-falso")
    return Escenario(**{**base, **kw})


def test_un_show_con_el_cerebro_real_sale_completo_sin_gasto_en_vacio(mundo_sim):
    sim = Simulacion(mundo_sim, "pixela", escenario(canario="CANARIO-9c1e"))
    r = sim.correr()
    assert r.ok, r.problemas
    llm = r.metricas["llm"]
    assert llm["llamadas"] == len(sim.openai.peticiones) > 20 and llm["costo_usd"] < 1.0
    assert set(llm["por_proposito"]) <= {"turno", "redaccion"} and llm["caché"] > 0.5
    assert "CANARIO-9c1e" not in json.dumps(sim.openai.peticiones, ensure_ascii=False)


@pytest.mark.parametrize("semilla", [1, 2])
def test_otras_noches_con_el_cerebro_real_tambien_pasan(mundo_sim, semilla):
    r = Simulacion(mundo_sim, "pixela", escenario(semilla=semilla)).correr()
    assert r.ok, r.problemas


def test_si_openai_cae_en_pleno_show_se_corta_el_circuito_y_el_show_sigue_con_respaldos(mundo_sim):
    caidas = [(15 * MINUTO, ["http500"] * 400)]
    sim = Simulacion(mundo_sim, "pixela", escenario(openai_fallas=caidas))
    r = sim.correr()
    assert r.ok, r.problemas
    llm = r.metricas["llm"]
    assert llm["por_resultado"].get("error_http", 0) >= 4
    assert llm["por_resultado"]["error_http"] < 40, "el corta-circuito frenó: no se siguió insistiendo en una caída"
    assert llm["bloqueadas"].get("corta_circuito", 0) > 0 and r.metricas["redacciones"]["tarde"] > 0
    assert r.metricas["saludos_dados"] == 20


def test_con_una_key_sin_saldo_el_show_sale_adelante_y_el_gasto_no_pasa_de_un_puñado_de_llamadas(mundo_sim):
    sim = Simulacion(mundo_sim, "pixela", escenario(openai_fallas=[(1 * MINUTO, ["sin_saldo"] * 500)]))
    r = sim.correr()
    assert r.ok, r.problemas
    assert r.metricas["llm"]["por_resultado"].get("error_http", 0) <= 6


def test_con_la_memoria_importada_el_show_pasa_y_los_recuerdos_llegan_sin_el_nombre_real(datos, personajes_dir):
    poner_secretos(datos, "pixela", {"terminos_protegidos": [NOMBRE_REAL]})
    n = nuevo_nucleo(datos, personajes_dir, RelojFalso())
    n.alta_personaje("pixela")
    sim = Simulacion(n, "pixela", escenario(memoria=MEMORIA_FALSA))
    r = sim.correr()
    assert r.ok, r.problemas
    cuerpo = json.dumps(sim.openai.peticiones, ensure_ascii=False)
    assert NOMBRE_REAL not in cuerpo and "Quirarte" not in cuerpo
    assert memoria.total(sim.p) > 0
