"""Volver a saludar y escribir en el chat (reglas del manager, 2026-12-16).

- El enfoque al público es cercano: a quien regresa se le saluda otra vez,
  con las limitaciones del chat (tope por persona, nada con mucha gente).
- Pixela puede escribir en el chat: si habla de su Instagram, el link se pega
  solo; las recetas y el manager también pueden mandar mensajes.
"""
import pytest
from fastapi.testclient import TestClient

from vtshow.db import de_json
from vtshow.errores import InvarianteRota, Rechazado
from vtshow.nucleo import cerebro, chat, ritmo
from vtshow.nucleo.eventos import Evento, procesar
from vtshow.personajes import validar
from vtshow.reloj import MINUTO, SEGUNDO

from conftest import cancion_en_fila, chat as escribir, en_vivo, nuevo_nucleo, pasar_gracia, poner_secretos


def regresos(p):
    return [dict(r) for r in p.db.todos("SELECT * FROM regresos ORDER BY id")]


def dichos(mundo):
    return [a.texto for a in mundo.voz.registro]


def hablar(p, mundo, texto, *, atiende=None, clave=None, **kw):
    tid = cerebro.proponer(p, texto=texto, atiende=atiende, clave=clave or f"k-{len(texto)}-{texto[:12]}",
                           intento=2, **kw)
    mundo.vaciar()
    return tid


def bandeja(p):
    return [dict(m) for m in p.db.todos("SELECT * FROM mensajes_chat ORDER BY id")]


# ── volver a saludar ──────────────────────────────────────────────

def test_quien_vuelve_tras_un_rato_se_saluda_otra_vez(p, reloj, mundo):
    en_vivo(p, reloj)
    escribir(p, "ana", "hola")
    mundo.vaciar()
    reloj.avanzar(25 * MINUTO)
    escribir(p, "ana", "ya cené, ¿qué me perdí?")
    mundo.vaciar()
    r, = regresos(p)
    assert r["motivo"] == "volvio" and r["saludado_en"] is not None
    regreso = [d for d in dichos(mundo) if "ana" in d][-1]
    assert regreso in [f.format(nombre="ana") for f in p.paquete.frases["saludo_regreso_uno"]]


def test_un_hola_de_nuevo_se_saluda_si_ya_paso_un_rato(p, reloj, mundo):
    en_vivo(p, reloj)
    escribir(p, "ana", "hola")
    mundo.vaciar()
    reloj.avanzar(5 * MINUTO)
    escribir(p, "ana", "holaaa")
    assert regresos(p) == [], "a los 5 minutos todavía no"
    reloj.avanzar(6 * MINUTO)
    escribir(p, "ana", "hola otra vez")
    r, = regresos(p)
    assert r["motivo"] == "saludo_otra_vez"


def test_no_se_saluda_mas_veces_que_el_tope(p, reloj, mundo):
    en_vivo(p, reloj)
    escribir(p, "ana", "hola")
    mundo.vaciar()
    for _ in range(5):
        reloj.avanzar(25 * MINUTO)
        escribir(p, "ana", "aquí sigo")
        mundo.vaciar()
    tope = p.paquete.biblia.config.saludos.max_por_persona
    assert len(regresos(p)) == tope - 1


def test_con_mucha_gente_el_regreso_no_es_seguro(p, reloj, mundo):
    en_vivo(p, reloj)
    escribir(p, "ana", "hola")
    mundo.vaciar()
    reloj.avanzar(25 * MINUTO)
    for i in range(12):
        escribir(p, f"fan{i % 6}", f"comentario número {i} sobre el juego")
        reloj.avanzar(4 * SEGUNDO)
    assert ritmo.medir(p).modo == "concurrido"
    escribir(p, "ana", "volví, ¿qué pasó?")
    assert regresos(p) == []


def test_una_sub_al_regresar_no_lleva_saludo_extra(p, reloj, mundo):
    en_vivo(p, reloj)
    escribir(p, "ana", "hola", uid="tw-ana")
    mundo.vaciar()
    reloj.avanzar(25 * MINUTO)
    procesar(p, Evento("twitch", "sub", "s1", "tw-ana", "ana"))
    assert regresos(p) == [], "la sub ya se agradece por nombre"
    assert p.db.valor("SELECT visto_en FROM llegadas") == reloj.ahora()


def test_si_no_se_alcanza_a_decir_el_regreso_caduca(p, reloj, mundo):
    en_vivo(p, reloj)
    escribir(p, "ana", "hola")
    mundo.vaciar()
    reloj.avanzar(25 * MINUTO)
    cancion_en_fila(p, reloj, duracion_ms=5 * MINUTO)
    pasar_gracia(p, reloj)
    tid = p.fila.tomar("c")["id"]  # la canción ya tiene la voz
    escribir(p, "ana", "ya volví")
    reloj.avanzar(4 * MINUTO)
    p.fila.recuperar()
    saludo = p.db.uno("SELECT estado FROM tareas WHERE json_extract(payload, '$.grupo') = 2")
    assert saludo["estado"] == "caducada" and regresos(p)[0]["saludado_en"] is None
    assert tid


def test_un_regreso_exige_un_primer_saludo(p, reloj):
    en_vivo(p, reloj)
    escribir(p, "ana", "hola")
    llegada = p.db.uno("SELECT id, persona_id, sesion_id FROM llegadas")
    with pytest.raises(InvarianteRota) as e:
        p.db.ejecutar("INSERT INTO regresos (sesion_id, persona_id, llegada_id, regreso_en, ausente_ms, motivo) "
                      "VALUES (?, ?, ?, ?, 0, 'volvio')", (llegada["sesion_id"], llegada["persona_id"], llegada["id"],
                                                          reloj.ahora()))
    assert e.value.codigo == "regreso_sin_saludo"


def test_volver_a_saludar_se_puede_apagar(p, reloj, mundo):
    p.paquete.biblia.config.saludos.volver_a_saludar = False
    en_vivo(p, reloj)
    escribir(p, "ana", "hola")
    mundo.vaciar()
    reloj.avanzar(40 * MINUTO)
    escribir(p, "ana", "hola de nuevo")
    assert regresos(p) == []


def test_un_hola_a_secas_lo_contesta_el_saludo_no_el_chat(p, reloj, mundo):
    en_vivo(p, reloj)
    hola = escribir(p, "ana", "holaaa")["interaccion_id"]
    pregunta = escribir(p, "beto", "hola, ¿qué vas a cantar hoy?")["interaccion_id"]
    vistos = [m["id"] for m in cerebro.contexto(p)["mensajes"]]
    assert hola not in vistos and pregunta in vistos
    mundo.vaciar()
    assert p.db.valor("SELECT estado_atencion FROM interacciones WHERE id = ?", (hola,)) == "atendido"


# ── links al chat ─────────────────────────────────────────────────

def test_si_habla_de_su_instagram_el_link_se_pega_al_terminar_la_frase(p, reloj, mundo):
    en_vivo(p, reloj)
    m = escribir(p, "ana", "¿tienes redes?")["interaccion_id"]
    mundo.vaciar()
    tid = cerebro.proponer(p, texto="¡Claro! Búscame en Instagram, ahí subo de todo.", atiende=[m], clave="k1")
    assert bandeja(p) == [], "nada se pega antes de decirlo"
    mundo.vaciar()
    msg, = bandeja(p)
    assert msg["texto"] == "Mi Instagram 💜 https://www.instagram.com/pixela.canal"
    assert msg["tarea_id"] == tid and msg["origen"] == "enlace" and msg["red"] == "twitch"


def test_los_links_respetan_los_candados_del_director(p, reloj, mundo):
    en_vivo(p, reloj)
    a, b, c, d = (escribir(p, f"fan{i}", f"pregunta {i} sobre ti")["interaccion_id"] for i in range(4))
    mundo.vaciar()
    hablar(p, mundo, "Síganme en Instagram, porfa.", atiende=[a])
    hablar(p, mundo, "En mi insta subo fotos de la maquila.", atiende=[b])
    assert len(bandeja(p)) == 1, "un link cada 3 minutos como máximo"
    reloj.avanzar(3 * MINUTO + SEGUNDO)
    hablar(p, mundo, "Y en Instagram también hay videos míos.", atiende=[c])
    assert len(bandeja(p)) == 1, "el mismo link no antes de 15 minutos"
    hablar(p, mundo, "Todas mis redes están en un solo lugar.", atiende=[d])
    assert [m["enlace"] for m in bandeja(p)] == ["instagram", "todo"]


def test_el_cerebro_puede_pedir_un_link_si_esta_libre(p, reloj, mundo):
    en_vivo(p, reloj)
    a, b = (escribir(p, f"fan{i}", f"pregunta {i}")["interaccion_id"] for i in range(2))
    mundo.vaciar()
    assert {e["clave"]: e["disponible"] for e in cerebro.contexto(p)["chat"]["enlaces"]}["bitabit"] is True
    hablar(p, mundo, "Les dejo en el chat el canal donde salgo con mi hermana.", atiende=[a], enlace="bitabit")
    assert [m["enlace"] for m in bandeja(p)] == ["bitabit"]
    with pytest.raises(Rechazado) as e:
        cerebro.proponer(p, texto="Ahí les va otro link en el chat.", atiende=[b], clave="k2", enlace="youtube")
    assert e.value.codigo == "enlace_reciente"
    with pytest.raises(Rechazado) as e:
        cerebro.proponer(p, texto="Ahí les va otro link en el chat.", atiende=[b], clave="k3", enlace="onlyfans")
    assert e.value.codigo == "enlace_desconocido"


def test_un_link_nunca_se_dice_en_voz(p, reloj):
    en_vivo(p, reloj)
    m = escribir(p, "ana", "¿tu insta?")["interaccion_id"]
    with pytest.raises(Rechazado) as e:
        cerebro.proponer(p, texto="Es https://www.instagram.com/pixela.canal, búscame.", atiende=[m], clave="k1")
    assert e.value.codigo == "formato"


# ── recetas y manager ─────────────────────────────────────────────

def test_la_cancion_avisa_en_el_chat_que_esta_sonando(p, reloj, mundo):
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj, "Amor eterno")
    mundo.vaciar()
    msg, = [m for m in bandeja(p) if m["tarea_id"] == tid]
    assert msg["origen"] == "receta" and "Amor eterno" in msg["texto"] and "!cancion" in msg["texto"]
    canto = next(t for t, n in mundo.escena.historial if n == "CANTO")
    assert msg["creado_en"] <= canto, "el aviso sale cuando empieza la canción"


def test_una_receta_no_puede_pegar_links_ajenos(p, reloj):
    from vtshow.recetas import parsear
    p.paquete.recetas["promo"] = parsear('1. chat: "Visiten https://ejemplo.com/gratis"\n', "promo")
    en_vivo(p, reloj)
    with pytest.raises(InvarianteRota) as e:
        p.encolar_receta("promo", tipo="seccion", prioridad=3, clave="promo-1", variables={})
    assert e.value.codigo == "link_no_permitido"


def test_el_manager_manda_al_chat_un_texto_o_un_link(p, reloj):
    en_vivo(p, reloj)
    cmd = p.app.comandos["pixela"]
    r = cmd.recibir(clave="c1", comando="mandar_al_chat", args={"texto": "Hoy hay sorteo a las 9, ¡no se vayan!"})
    assert r["estado"] == "hecho"
    r = cmd.recibir(clave="c2", comando="mandar_al_chat", args={"enlace": "todo"})
    assert r["estado"] == "hecho"
    assert [m["texto"] for m in bandeja(p)] == ["Hoy hay sorteo a las 9, ¡no se vayan!",
                                                "Todas mis redes 💜 https://linktr.ee/pixela.canal"]
    r = cmd.recibir(clave="c3", comando="mandar_al_chat", args={"enlace": "facebook"})
    assert r["estado"] == "rechazado" and r["resultado"]["codigo"] == "enlace_desconocido"


def test_al_chat_solo_se_escribe_al_aire(p, reloj):
    sid = p.abrir_sesion(turno_ref=None, inicio=reloj.ahora(), fin=reloj.ahora() + MINUTO)
    p.poner_estado_sesion(sid, "espera")
    r = p.app.comandos["pixela"].recibir(clave="c1", comando="mandar_al_chat", args={"texto": "Ya casi empezamos"})
    assert r["estado"] == "fallido" and r["resultado"]["codigo"] == "chat_solo_al_aire"


def test_el_chat_pasa_por_el_filtro_de_salida(datos, personajes_dir, reloj):
    poner_secretos(datos, "pixela", {"terminos_protegidos": ["Fulano Verdadero"]})
    n = nuevo_nucleo(datos, personajes_dir, reloj)
    n.alta_personaje("pixela")
    p = n.personaje("pixela")
    en_vivo(p, reloj)
    r = n.comandos["pixela"].recibir(clave="c1", comando="mandar_al_chat", args={"texto": "Saludos de Fulano Verdadero"})
    assert r["estado"] == "rechazado" and r["resultado"]["codigo"] == "filtro_salida"
    assert bandeja(p) == []


# ── mandar: la ingesta toma, manda y avisa ────────────────────────

def test_uno_a_la_vez_con_pausa_y_reintentos(p, reloj):
    en_vivo(p, reloj)
    for i in range(3):
        chat.encolar(p, texto=f"aviso {i}", origen="manager", clave=f"m{i}")
    m1 = chat.tomar(p, "ing", "twitch")
    assert chat.tomar(p, "ing", "twitch") is None, "uno a la vez por red"
    chat.enviado(p, m1["id"], "ing")
    assert chat.tomar(p, "ing", "twitch") is None, "pausa entre mensajes"
    reloj.avanzar(p.paquete.chat.min_entre_mensajes_ms)
    m2 = chat.tomar(p, "ing", "twitch")
    assert m2["texto"] == "aviso 1"
    for intento in range(1, 4):
        chat.fallido(p, m2["id"], "ing", "Twitch respondió 429")
        if intento < 3:
            assert chat.tomar(p, "ing", "twitch")["id"] == m2["id"], "se reintenta el mismo"
    assert chat.mensaje(p, m2["id"])["estado"] == "fallido"
    assert chat.tomar(p, "ing", "twitch")["texto"] == "aviso 2", "y sigue con el siguiente"
    assert any("no se pudo mandar al chat" in a["mensaje"] for a in p.salud.alarmas_abiertas())


def test_lo_que_no_salio_a_tiempo_ya_no_se_manda(p, reloj):
    en_vivo(p, reloj)
    mid, = chat.encolar(p, texto="aviso viejo", origen="manager", clave="m1")
    reloj.avanzar(p.paquete.chat.caducidad_s * SEGUNDO + 1)
    assert chat.tomar(p, "ing", "twitch") is None
    assert chat.mensaje(p, mid)["estado"] == "caducado"


def test_si_la_ingesta_muere_con_un_mensaje_vuelve_a_la_bandeja(p, reloj):
    en_vivo(p, reloj)
    mid, = chat.encolar(p, texto="aviso", origen="manager", clave="m1")
    chat.tomar(p, "ing-1", "twitch")
    reloj.avanzar(chat.LEASE_CHAT_MS + 1)
    chat.recuperar(p)
    assert chat.tomar(p, "ing-2", "twitch")["id"] == mid
    with pytest.raises(InvarianteRota) as e:
        chat.enviado(p, mid, "ing-1")
    assert e.value.codigo == "mensaje_ajeno"


def test_al_terminar_el_stream_lo_pendiente_se_cancela(nucleo, p, reloj):
    sid = en_vivo(p, reloj)
    mid, = chat.encolar(p, texto="aviso", origen="manager", clave="m1")
    nucleo.programador.terminar_sesion(p, sid, "prueba")
    assert chat.mensaje(p, mid)["estado"] == "cancelado"


def test_dos_redes_dos_mensajes(p, reloj):
    p.paquete.chat.redes = ["twitch", "youtube"]
    en_vivo(p, reloj)
    ids = chat.encolar(p, texto="aviso para todos", origen="manager", clave="m1")
    assert [chat.mensaje(p, i)["red"] for i in ids] == ["twitch", "youtube"]
    with pytest.raises(Rechazado) as e:
        chat.encolar(p, texto="x" * 201, origen="manager", clave="m2")
    assert e.value.codigo == "larga", "en YouTube caben 200 caracteres"


def test_esquema_del_chat(p, reloj):
    sid = en_vivo(p, reloj)
    with pytest.raises(InvarianteRota) as e:
        p.db.ejecutar("INSERT INTO mensajes_chat (sesion_id, red, texto, origen, clave_idempotencia, creado_en, "
                      "caduca_en) VALUES (?, 'twitch', 'x', 'enlace', 'k', 1, 2)", (sid,))
    assert e.value.codigo == "chat_enlace_con_clave"
    chat.encolar(p, texto="a", origen="manager", clave="a")
    chat.encolar(p, texto="b", origen="manager", clave="b")
    p.db.ejecutar("UPDATE mensajes_chat SET estado = 'enviando', lease_dueno = 'x', lease_hasta = 9 WHERE id = 1")
    with pytest.raises(InvarianteRota) as e:
        p.db.ejecutar("UPDATE mensajes_chat SET estado = 'enviando', lease_dueno = 'x', lease_hasta = 9 WHERE id = 2")
    assert e.value.codigo == "un_envio_por_red"


def test_api_del_chat_para_la_ingesta(nucleo, p, reloj):
    from vtshow.api.app import crear_app
    from vtshow.api.auth import Tokens
    tokens = Tokens()
    t = {c: tokens.nuevo(c, ["pixela"]) for c in ["ingesta", "cerebro"]}
    cliente = TestClient(crear_app(nucleo, tokens, programar_cada_s=None))
    h = lambda c: {"Authorization": f"Bearer {t[c]}"}
    en_vivo(p, reloj)
    chat.encolar(p, texto="aviso", origen="manager", clave="m1")
    assert cliente.post("/v1/personajes/pixela/chat/tomar", json={"dueno": "x", "red": "twitch"},
                        headers=h("cerebro")).status_code == 403
    m = cliente.post("/v1/personajes/pixela/chat/tomar", json={"dueno": "ing", "red": "twitch"}, headers=h("ingesta"))
    assert m.status_code == 200 and m.json()["texto"] == "aviso"
    r = cliente.post(f"/v1/personajes/pixela/chat/{m.json()['id']}/enviado", json={"dueno": "ing"}, headers=h("ingesta"))
    assert r.json()["estado"] == "enviado"


# ── el paquete ────────────────────────────────────────────────────

def test_validar_revisa_los_links(personajes_dir):
    ruta = personajes_dir / "pixela" / "chat.yaml"
    ruta.write_text(ruta.read_text(encoding="utf-8").replace("https://www.instagram.com", "http://www.instagram.com"),
                    encoding="utf-8")
    assert any("https" in x for x in validar(personajes_dir / "pixela"))


def test_validar_revisa_los_pasos_de_enlace(personajes_dir):
    ruta = personajes_dir / "pixela" / "recetas" / "promo.md"
    ruta.write_text("1. enlace: facebook\n", encoding="utf-8")
    assert any("facebook" in x for x in validar(personajes_dir / "pixela"))


def test_la_simulacion_saluda_regresos_y_escribe_al_chat_sin_problemas(datos, personajes_dir):
    from vtshow.reloj import HORA, RelojFalso
    from vtshow.simulacion import Escenario, Simulacion
    reloj = RelojFalso()
    n = nuevo_nucleo(datos, personajes_dir, reloj)
    n.alta_personaje("pixela")
    r = Simulacion(n, "pixela", Escenario(duracion_ms=2 * HORA, canario="CANARIO-7731")).correr()
    assert r.ok, r.problemas
    assert r.metricas["saludos_de_regreso"] > 0 and r.metricas["mensajes_al_chat"]["receta"] == 3
    assert de_json(n.personaje("pixela").db.valor("SELECT contenido FROM resumenes_sesion"))["mensajes_al_chat"] > 0
