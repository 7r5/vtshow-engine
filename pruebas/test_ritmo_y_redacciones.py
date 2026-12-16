"""Ritmo del chat y redacciones (reglas del manager, 2026-12-16).

- Con poca gente responde cada mensaje y desarrolla cada cosa; con mucha
  gente elige a quién responder y deja ir lo que esperó demasiado.
- Nada de frases exactas: las recetas describen qué decir y el Cerebro lo
  escribe; la frase de respaldo solo suena si no llegó a tiempo.
"""
import pytest
from fastapi.testclient import TestClient

from vtshow.errores import InvarianteRota, Rechazado
from vtshow.nucleo import cerebro, redacciones, ritmo
from vtshow.nucleo.eventos import Evento, procesar
from vtshow.recetas import RecetaInvalida, parsear
from vtshow.recetas.interprete import materializar, validar as validar_receta
from vtshow.reloj import MINUTO, SEGUNDO

from conftest import cancion_en_fila, chat, en_vivo, pasar_gracia, poner_secretos


def mensajes(p, n, *, cada_ms=4 * SEGUNDO, reloj=None, texto="mensaje número {i} del chat", usuarios=None):
    ids = []
    for i in range(n):
        usuario = usuarios[i % len(usuarios)] if usuarios else f"fan{i % 7}"
        ids.append(chat(p, usuario, texto.format(i=i))["interaccion_id"])
        if reloj:
            reloj.avanzar(cada_ms)
    return ids


def decir(p, mundo, texto, atiende=None, **kw):
    tid = cerebro.proponer(p, texto=texto, clave=f"k-{texto[:20]}-{len(texto)}", atiende=atiende, intento=2, **kw)
    mundo.vaciar()
    return tid


# ── ritmo: cómo se mide ───────────────────────────────────────────

def test_poca_gente_es_tranquilo_y_mucho_chat_es_concurrido(p, reloj):
    en_vivo(p, reloj)
    mensajes(p, 2, reloj=reloj, cada_ms=20 * SEGUNDO)
    assert ritmo.medir(p).modo == "tranquilo"
    mensajes(p, 12, reloj=reloj, cada_ms=4 * SEGUNDO)
    assert ritmo.medir(p).modo == "concurrido"
    reloj.avanzar(3 * MINUTO)  # el chat se calma, pero quedaron 14 sin responder: sigue sin alcanzar la voz
    assert ritmo.medir(p).modo == "concurrido"
    assert ritmo.depurar(p) == 14  # esperaron más de un minuto: se dejan ir
    mensajes(p, 1, reloj=reloj)
    assert ritmo.medir(p).modo == "tranquilo"


def test_cuarenta_mirando_en_silencio_no_es_un_chat_concurrido(p, reloj):
    en_vivo(p, reloj)
    ritmo.registrar_audiencia(p, "twitch", 30)
    ritmo.registrar_audiencia(p, "youtube", 15)
    assert ritmo.espectadores(p) == 45
    mensajes(p, 2, reloj=reloj, cada_ms=30 * SEGUNDO)
    assert ritmo.medir(p).modo == "normal", "mucha gente pero chat quieto: ni tranquilo ni concurrido"
    mensajes(p, 6, reloj=reloj, cada_ms=8 * SEGUNDO)
    assert ritmo.medir(p).modo == "concurrido", "mucha gente y chat activo"


def test_la_ultima_medicion_de_cada_red_es_la_que_cuenta(p, reloj):
    en_vivo(p, reloj)
    ritmo.registrar_audiencia(p, "twitch", 50)
    reloj.avanzar(MINUTO)
    ritmo.registrar_audiencia(p, "twitch", 8)
    assert ritmo.espectadores(p) == 8
    reloj.avanzar(11 * MINUTO)
    assert ritmo.espectadores(p) is None, "una medición vieja ya no dice nada"


# ── ritmo: a quién se responde ────────────────────────────────────

def test_con_poca_gente_el_cerebro_ve_todos_los_mensajes(p, reloj):
    en_vivo(p, reloj)
    mensajes(p, 3, reloj=reloj, cada_ms=30 * SEGUNDO)
    ctx = cerebro.contexto(p)
    assert ctx["ritmo"]["modo"] == "tranquilo" and len(ctx["mensajes"]) == 3
    assert "cada mensaje" in ctx["ritmo"]["pauta"]


def test_con_mucha_gente_solo_ve_los_mas_importantes_y_nunca_pierde_lo_serio(p, reloj):
    en_vivo(p, reloj)
    mensajes(p, 14, reloj=reloj, cada_ms=3 * SEGUNDO, texto="jaja {i}")
    pregunta = chat(p, "luis", "¿Pixela, qué canción vas a cantar después?")["interaccion_id"]
    serio = chat(p, "marta", "perdí mi trabajo hoy")["interaccion_id"]
    manager = procesar(p, Evento("twitch", "chat", "mg1", "tw-7r5", "7r5gg", texto="ok"))["interaccion_id"]
    ctx = cerebro.contexto(p)
    assert ctx["ritmo"]["modo"] == "concurrido"
    vistos = [m["id"] for m in ctx["mensajes"]]
    assert len(vistos) == p.paquete.biblia.config.ritmo.responder_en_concurrido
    assert {pregunta, serio, manager} <= set(vistos)
    assert ctx["ritmo"]["sin_mostrar"] == 17 - len(vistos)
    assert vistos == sorted(vistos), "los elegidos van en orden de llegada"


def test_puntaje_prefiere_preguntas_y_menciones_a_risas(p):
    base = {"texto": "jaja"}
    assert ritmo.puntaje(p, {"texto": "¿cómo te fue hoy en el trabajo?"}) > ritmo.puntaje(p, base)
    assert ritmo.puntaje(p, {"texto": "Pixela eres lo máximo de verdad"}) > ritmo.puntaje(p, base)
    assert ritmo.puntaje(p, {"texto": "PogChamp", "es_emote": True}) < ritmo.puntaje(p, base)


# ── ritmo: desarrollar cada cosa (continuaciones) ─────────────────

def test_con_poca_gente_desarrolla_lo_que_dijo_hasta_tres_lineas(p, reloj, mundo):
    en_vivo(p, reloj)
    m, = mensajes(p, 1, texto="¿te gusta el ska?")
    mundo.vaciar()
    raiz = decir(p, mundo, "¡Me encanta el ska! Es pura energía.", atiende=[m])
    textos = ["Mi favorita es una de Panteón Rococó, la canto en la regadera.",
              "Una vez intenté bailar ska y casi me desarmo un brazo.",
              "Si algún día me la piden, la preparo con todo el corazón."]
    anterior = raiz
    for i, texto in enumerate(textos, start=1):
        cont = cerebro.contexto(p)["ritmo"]["puede_continuar"]
        assert cont == {"tarea_id": anterior, "quedan": 4 - i}
        nueva = decir(p, mundo, texto, continua=anterior)
        assert p.fila.detalle(nueva)["payload"]["hilo"] == {"raiz": raiz, "n": i, "continua_de": anterior}
        anterior = nueva
    assert cerebro.contexto(p)["ritmo"]["puede_continuar"] is None
    with pytest.raises(Rechazado) as e:
        cerebro.proponer(p, texto="Y otra cosa más del ska que se me ocurre.", clave="k5", continua=anterior)
    assert e.value.codigo == "hilo_agotado"


def test_no_desarrolla_si_alguien_espera_respuesta(p, reloj, mundo):
    en_vivo(p, reloj)
    m, = mensajes(p, 1, texto="¿qué cenaste?")
    mundo.vaciar()
    raiz = decir(p, mundo, "Cené tacos de canasta, como buena cyborg.", atiende=[m])
    chat(p, "beto", "¿y de qué eran?")
    assert cerebro.contexto(p)["ritmo"]["puede_continuar"] is None
    with pytest.raises(Rechazado) as e:
        cerebro.proponer(p, texto="Eran de chicharrón y de papa, mis favoritos.", clave="k2", continua=raiz)
    assert e.value.codigo == "hay_mensajes_pendientes"


def test_solo_se_desarrolla_la_ultima_linea_y_mientras_esta_fresca(p, reloj, mundo):
    en_vivo(p, reloj)
    a, b = mensajes(p, 2, texto="pregunta {i} sobre tu día")
    mundo.vaciar()
    primera = decir(p, mundo, "Mi día estuvo tranquilo, gracias por preguntar.", atiende=[a])
    decir(p, mundo, "Hoy no fui a la maquila, me tocó descanso.", atiende=[b])
    with pytest.raises(Rechazado) as e:
        cerebro.proponer(p, texto="Y del descanso, dormí como piedra.", clave="k3", continua=primera)
    assert e.value.codigo == "hilo_vencido"
    ultima = cerebro.contexto(p)["ritmo"]["puede_continuar"]["tarea_id"]
    reloj.avanzar(p.paquete.biblia.config.ritmo.continuar_dentro_de_s * SEGUNDO + SEGUNDO)
    assert cerebro.contexto(p)["ritmo"]["puede_continuar"] is None
    with pytest.raises(Rechazado) as e:
        cerebro.proponer(p, texto="Y del descanso, dormí como piedra.", clave="k4", continua=ultima)
    assert e.value.codigo == "hilo_vencido"


def test_con_mucha_gente_no_se_desarrolla(p, reloj, mundo):
    en_vivo(p, reloj)
    ids = mensajes(p, 12, reloj=reloj, cada_ms=3 * SEGUNDO)
    mundo.vaciar()
    raiz = decir(p, mundo, "¡Cuánta gente! Hola a todos los que van llegando.", atiende=ids)
    assert ritmo.medir(p).modo == "concurrido"
    with pytest.raises(Rechazado) as e:
        cerebro.proponer(p, texto="Y les cuento que hoy viene algo especial.", clave="k6", continua=raiz)
    assert e.value.codigo == "concurrido"


# ── ritmo: dejar ir lo que esperó demasiado ───────────────────────

def test_con_mucha_gente_lo_que_espera_mas_de_un_minuto_se_deja_ir_menos_lo_serio(p, reloj):
    en_vivo(p, reloj)
    serio = chat(p, "marta", "estoy mal, me siento mal hoy")["interaccion_id"]
    viejos = mensajes(p, 12, reloj=reloj, cada_ms=4 * SEGUNDO, texto="qué onda con el ska {i}")
    reloj.avanzar(15 * SEGUNDO)
    assert ritmo.medir(p).modo == "concurrido"
    ritmo.depurar(p)
    estados = {i: p.db.valor("SELECT estado_atencion FROM interacciones WHERE id = ?", (i,)) for i in viejos}
    assert estados[viejos[0]] == "ignorado" and estados[viejos[-1]] == "nuevo"
    assert p.db.valor("SELECT estado_atencion FROM interacciones WHERE id = ?", (serio,)) == "nuevo"


def test_con_poca_gente_nunca_se_deja_ir_un_mensaje(p, reloj):
    en_vivo(p, reloj)
    m, = mensajes(p, 1)
    reloj.avanzar(30 * MINUTO)
    assert ritmo.medir(p).modo == "tranquilo" and ritmo.depurar(p) == 0
    assert p.db.valor("SELECT estado_atencion FROM interacciones WHERE id = ?", (m,)) == "nuevo"


def test_lo_que_espero_mientras_cantaba_no_cuenta(p, reloj, mundo):
    p.paquete.biblia.config.ritmo.espera_maxima_s["tranquilo"] = 60
    en_vivo(p, reloj)
    cancion_en_fila(p, reloj, duracion_ms=3 * MINUTO)
    pasar_gracia(p, reloj)
    reloj.en(reloj.ahora() + 30 * SEGUNDO, lambda: chat(p, "ana", "¡qué bonita canción!"))
    reloj.en(reloj.ahora() + 2 * MINUTO, lambda: ritmo.depurar(p))  # a media canción: no cuenta
    mundo.vaciar()
    m = p.db.valor("SELECT id FROM interacciones WHERE texto = '¡qué bonita canción!'")
    ritmo.depurar(p)
    assert p.db.valor("SELECT estado_atencion FROM interacciones WHERE id = ?", (m,)) == "nuevo"
    reloj.avanzar(61 * SEGUNDO)
    ritmo.depurar(p)
    assert p.db.valor("SELECT estado_atencion FROM interacciones WHERE id = ?", (m,)) == "ignorado"


# ── recetas que describen en vez de dictar ────────────────────────

FRASES = {"comentario": ["¡Qué bonita {titulo}!"], "sub": ["¡{nombre}, gracias por la sub!"]}


def test_improvisar_se_escribe_como_descripcion_con_respaldo():
    r = parsear("1. improvisar: comenta en corto «{titulo}» [largo: 90] [respaldo: @comentario] (opcional)\n"
                "2. improvisar: agradece a {nombre} [incluir: {nombre}] [voz: feliz] [respaldo: @sub]\n", "x")
    a, b = materializar(r, frases=FRASES, variables={"titulo": "Amor eterno", "nombre": "Pedrito"},
                        semilla="s", escenas={})
    assert a.tipo == "decir" and a.texto == "¡Qué bonita Amor eterno!" and not a.obligatorio
    assert a.parametros == {"improvisar": "comenta en corto «Amor eterno»", "incluir": [], "largo_maximo": 90}
    assert b.parametros["incluir"] == ["Pedrito"] and b.parametros["emocion"] == "feliz"


@pytest.mark.parametrize("linea, error", [
    ("1. improvisar: comenta la canción\n", "respaldo"),
    ("1. decir: hola [respaldo: @sub]\n", "solo aplican"),
    ("1. improvisar: algo [largo: 5] [respaldo: @sub]\n", "largo"),
    ("1. improvisar: algo [respaldo: @sub] [respaldo: @sub]\n", "repetida"),
])
def test_improvisar_mal_escrito_se_rechaza(linea, error):
    with pytest.raises(RecetaInvalida, match=error):
        parsear(linea, "x")


def test_validar_encuentra_respaldos_inexistentes():
    r = parsear("1. improvisar: algo [respaldo: @no_existe]\n", "x")
    assert any("no_existe" in x for x in validar_receta(r, frases=FRASES, escenas={}, expresiones=[]))


# ── redacciones: el Cerebro escribe, la voz espera poco ───────────

def test_la_cancion_pide_sus_lineas_al_encolarse_y_dice_las_del_cerebro(p, reloj, mundo):
    en_vivo(p, reloj)
    escritas = mundo.con_cerebro(lambda r: "Esta va con todo para todos, ¡a cantar!" if "presenta" in r["descripcion"]
                                 else "Uf, se me enchinó el cableado.")
    tid = cancion_en_fila(p, reloj, "Amor eterno")
    pendientes = redacciones.pendientes(p)
    assert [r["descripcion"][:13] for r in pendientes] == ["presenta la c", "haz un coment"]
    assert pendientes[1]["largo_maximo"] == 90
    mundo.vaciar()
    dichos = [a.texto for a in mundo.voz.registro]
    assert "Esta va con todo para todos, ¡a cantar!" in dichos
    assert dichos[-1] == "Uf, se me enchinó el cableado."
    frases = p.paquete.frases
    assert not any(d in frases["presentacion_cancion"] + frases["comentario_cancion"] for d in dichos)
    assert len(escritas) == 2 and p.fila.detalle(tid)["estado"] == "hecha"
    assert p.db.valor("SELECT COUNT(*) FROM redacciones WHERE estado = 'usada'") == 2


def test_sin_cerebro_suena_el_respaldo_tras_una_espera_corta(p, reloj, mundo):
    en_vivo(p, reloj)
    inicio = reloj.ahora()
    procesar(p, Evento("twitch", "sub", "s1", "tw-pedrito", "Pedrito"))
    mundo.vaciar()
    gracias = next(a for a in mundo.voz.registro if "Pedrito" in a.texto and "sub" in a.texto)
    assert gracias.texto in [f.format(nombre="Pedrito") for f in p.paquete.frases["sub"]]
    assert gracias.inicio - inicio <= redacciones.gracia_ms(p) + SEGUNDO
    assert p.db.valor("SELECT estado FROM redacciones WHERE tipo = 'sub'") == "tarde"


def test_gracias_por_la_sub_pedrito_lo_escribe_el_cerebro(p, reloj, mundo):
    en_vivo(p, reloj)
    mundo.con_cerebro(lambda r: f"¡{r['debe_incluir'][0]}, mil gracias por la sub, te quiero!")
    procesar(p, Evento("twitch", "sub", "s1", "tw-pedrito", "Pedrito"))
    mundo.vaciar()
    assert "¡Pedrito, mil gracias por la sub, te quiero!" in [a.texto for a in mundo.voz.registro]


def test_mientras_espera_la_redaccion_nada_se_le_adelanta(p, reloj, mundo):
    en_vivo(p, reloj)
    p.fila.encolar(tipo="linea", prioridad=5, origen="cerebro", clave="charla", texto="Una línea del chat.")
    procesar(p, Evento("twitch", "sub", "s1", "tw-pedrito", "Pedrito", nombre="Pedrito"))
    assert p.fila.tomar("c") is None, "la sub espera su redacción y la charla no se le adelanta"
    for r in redacciones.pendientes(p):
        redacciones.cumplir(p, r["id"], texto=f"¡{r['debe_incluir'][0]}, gracias, gracias, gracias por la sub!"
                            if r["tipo"] == "sub" else f"¡Hola, {r['debe_incluir'][0]}, qué gusto!")
    mundo.vaciar()
    dichos = [a.texto for a in mundo.voz.registro]
    assert dichos == ["¡Pedrito, gracias, gracias, gracias por la sub!", "¡Hola, Pedrito, qué gusto!",
                      "Una línea del chat."]


def test_sin_el_nombre_no_sirve(p, reloj):
    en_vivo(p, reloj)
    procesar(p, Evento("twitch", "sub", "s1", "tw-pedrito", "Pedrito"))
    r, = [x for x in redacciones.pendientes(p) if x["tipo"] == "sub"]
    assert r["debe_incluir"] == ["Pedrito"]
    with pytest.raises(Rechazado) as e:
        redacciones.cumplir(p, r["id"], texto="¡Gracias por la sub, de verdad!")
    assert e.value.codigo == "falta_nombre"
    assert redacciones.pendientes(p)[0]["ultimo_rechazo"].startswith("falta_nombre")
    assert redacciones.cumplir(p, r["id"], texto="¡pedrito, gracias por la sub!")["estado"] == "lista"


def test_lo_corto_tiene_que_ser_corto(p, reloj):
    en_vivo(p, reloj)
    cancion_en_fila(p, reloj)
    comentario = redacciones.pendientes(p)[1]
    with pytest.raises(Rechazado) as e:
        redacciones.cumplir(p, comentario["id"], texto="Qué canción tan hermosa, me hizo recordar muchas cosas de "
                                                       "cuando era chiquita y me armaban en Puebla con cariño.")
    assert e.value.codigo == "larga"


def test_lo_improvisado_pasa_por_el_filtro_de_salida(datos, personajes_dir, reloj):
    from conftest import nuevo_nucleo
    poner_secretos(datos, "pixela", {"terminos_protegidos": ["Fulano Verdadero"]})
    n = nuevo_nucleo(datos, personajes_dir, reloj)
    n.alta_personaje("pixela")
    p = n.personaje("pixela")
    en_vivo(p, reloj)
    procesar(p, Evento("twitch", "sub", "s1", "tw-pedrito", "Pedrito"))
    r, = [x for x in redacciones.pendientes(p) if x["tipo"] == "sub"]
    with pytest.raises(Rechazado) as e:
        redacciones.cumplir(p, r["id"], texto="¡Pedrito, gracias! Le diré a Fulano Verdadero.")
    assert e.value.codigo == "filtro_salida"


def test_si_llega_tarde_ya_no_cambia_lo_que_se_dijo(p, reloj, mundo):
    en_vivo(p, reloj)
    procesar(p, Evento("twitch", "sub", "s1", "tw-pedrito", "Pedrito"))
    r, = [x for x in redacciones.pendientes(p) if x["tipo"] == "sub"]
    mundo.vaciar()
    with pytest.raises(Rechazado) as e:
        redacciones.cumplir(p, r["id"], texto="¡Pedrito, gracias por la sub!")
    assert e.value.codigo == "redaccion_cerrada"


def test_el_saludo_que_suma_nombres_pide_otra_redaccion_con_todos(p, reloj):
    en_vivo(p, reloj)
    cancion_en_fila(p, reloj)
    p.fila.tomar("c")  # la canción ocupa la voz; los saludos se juntan detrás
    chat(p, "ana", "hola")
    chat(p, "beto", "buenas")
    saludos = [r for r in redacciones.pendientes(p) if r["tipo"] == "saludo"]
    assert len(saludos) == 1 and saludos[0]["debe_incluir"] == ["ana", "beto"]
    assert p.db.valor("SELECT COUNT(*) FROM redacciones WHERE tipo = 'saludo' AND estado = 'obsoleta'") == 1


def test_con_mucha_gente_los_saludos_van_directo_con_frase(p, reloj):
    en_vivo(p, reloj)
    mensajes(p, 12, reloj=reloj, cada_ms=3 * SEGUNDO, usuarios=["ana"])
    assert ritmo.medir(p).modo == "concurrido"
    chat(p, "zoe", "hola a todos")
    payload = p.db.valor("SELECT payload FROM tareas WHERE tipo = 'saludo' AND payload LIKE '%' || ? || '%'",
                         (str(p.db.valor("SELECT id FROM personas WHERE nombre_publico = 'zoe'")),))
    assert "redaccion" not in payload


def test_una_redaccion_usada_no_revive(p, reloj, mundo):
    en_vivo(p, reloj)
    mundo.con_cerebro(lambda r: f"¡{r['debe_incluir'][0]}, gracias por la sub!")
    procesar(p, Evento("twitch", "sub", "s1", "tw-pedrito", "Pedrito"))
    mundo.vaciar()
    rid = p.db.valor("SELECT id FROM redacciones WHERE estado = 'usada'")
    with pytest.raises(InvarianteRota) as e:
        p.db.ejecutar("UPDATE redacciones SET estado = 'pendiente' WHERE id = ?", (rid,))
    assert e.value.codigo == "redaccion_cerrada"
    with pytest.raises(InvarianteRota) as e:
        p.db.ejecutar("UPDATE redacciones SET texto = 'otra cosa' WHERE id = ?", (rid,))
    assert e.value.codigo == "redaccion_cerrada"


def test_lista_sin_texto_no_existe(p, reloj):
    en_vivo(p, reloj)
    procesar(p, Evento("twitch", "sub", "s1", "tw-pedrito", "Pedrito"))
    with pytest.raises(InvarianteRota) as e:
        p.db.ejecutar("UPDATE redacciones SET estado = 'lista' WHERE tipo = 'sub'")
    assert e.value.codigo == "redaccion_con_texto"


def test_el_cerebro_ve_las_redacciones_primero_en_su_contexto(p, reloj):
    en_vivo(p, reloj)
    procesar(p, Evento("twitch", "sub", "s1", "tw-pedrito", "Pedrito"))
    ctx = cerebro.contexto(p)
    assert ctx["redacciones"][0]["tipo"] == "sub" and ctx["reglas"].startswith("Primero escribe las «redacciones»")
    assert 0 < ctx["redacciones"][0]["urgente_en_ms"] <= redacciones.gracia_ms(p)


# ── por la API ────────────────────────────────────────────────────

@pytest.fixture
def api(nucleo):
    from vtshow.api.app import crear_app
    from vtshow.api.auth import Tokens
    tokens = Tokens()
    t = {c: tokens.nuevo(c, ["pixela"]) for c in ["ingesta", "cerebro"]}
    return TestClient(crear_app(nucleo, tokens, programar_cada_s=None)), t


def h(token):
    return {"Authorization": f"Bearer {token}"}


def test_api_audiencia_y_redacciones(api, p, reloj):
    cliente, t = api
    en_vivo(p, reloj)
    r = cliente.post("/v1/personajes/pixela/audiencia", json={"red": "twitch", "espectadores": 12}, headers=h(t["ingesta"]))
    assert r.status_code == 200 and r.json()["ritmo"] == "tranquilo"
    assert cliente.post("/v1/personajes/pixela/audiencia", json={"red": "twitch", "espectadores": 1},
                        headers=h(t["cerebro"])).status_code == 403
    procesar(p, Evento("twitch", "sub", "s1", "tw-pedrito", "Pedrito"))
    lista = cliente.get("/v1/personajes/pixela/redacciones", headers=h(t["cerebro"])).json()
    rid = next(x["id"] for x in lista if x["tipo"] == "sub")
    malo = cliente.post(f"/v1/personajes/pixela/redacciones/{rid}", json={"texto": "¡Gracias!"}, headers=h(t["cerebro"]))
    assert malo.status_code == 422 and malo.json()["codigo"] == "falta_nombre"
    bueno = cliente.post(f"/v1/personajes/pixela/redacciones/{rid}", json={"texto": "¡Pedrito, gracias por la sub!"},
                         headers=h(t["cerebro"]))
    assert bueno.status_code == 200 and bueno.json()["estado"] == "lista"
    assert cliente.post(f"/v1/personajes/pixela/redacciones/{rid}", json={"texto": "¡Pedrito, otra vez gracias!"},
                        headers=h(t["ingesta"])).status_code == 403


# ── el show completo ──────────────────────────────────────────────

def test_sin_cerebro_el_show_sale_completo_con_frases_de_respaldo(datos, personajes_dir):
    from conftest import nuevo_nucleo
    from vtshow.reloj import HORA, RelojFalso
    from vtshow.simulacion import Escenario, Simulacion
    reloj = RelojFalso()
    n = nuevo_nucleo(datos, personajes_dir, reloj)
    n.alta_personaje("pixela")
    r = Simulacion(n, "pixela", Escenario(duracion_ms=HORA, mensajes=120, personas=20, canciones=2,
                                        cerebro_caido=True)).correr()
    assert r.ok, r.problemas
    assert "usada" not in r.metricas["redacciones"] and r.metricas["redacciones"]["tarde"] > 0, \
        "todo salió con su respaldo"


def test_lo_que_va_despues_de_ceder_se_puede_escribir_hasta_que_la_voz_llega(p, reloj, mundo):
    """Una receta que cede la voz: su redacción pasa a la tarea que sigue y no se pierde."""
    p.paquete.recetas["prueba"] = parsear(
        "1. decir: \"Primero esto.\"\n2. ceder\n"
        "3. improvisar: comenta en corto «{titulo}» [largo: 90] [respaldo: @comentario_cancion]\n", "prueba")
    en_vivo(p, reloj)
    tid = p.encolar_receta("prueba", tipo="seccion", prioridad=3, clave="prueba-1", variables={"titulo": "Amor eterno"})
    c = mundo.conductor()
    assert c.ejecutar_una()["id"] == tid
    sigue = p.db.valor("SELECT id FROM tareas WHERE json_extract(payload, '$.sigue_de') = ?", (tid,))
    r, = redacciones.pendientes(p)
    assert p.db.valor("SELECT tarea_id FROM redacciones WHERE id = ?", (r["id"],)) == sigue
    redacciones.cumplir(p, r["id"], texto="Ay, qué bonita me quedó, eh.")
    c.ejecutar_una()
    assert mundo.voz.registro[-1].texto == "Ay, qué bonita me quedó, eh."


def test_la_voz_y_el_cerebro_van_en_el_mismo_orden(p, reloj):
    """La redacción que la voz va a necesitar primero es la primera que ve el Cerebro."""
    en_vivo(p, reloj)
    cancion_en_fila(p, reloj)
    procesar(p, Evento("twitch", "sub", "s1", "tw-pedrito", "Pedrito"))
    tipos = [r["tipo"] for r in redacciones.pendientes(p)]
    assert tipos[0] == "sub" and tipos.index("saludo") < tipos.index("cancion")
