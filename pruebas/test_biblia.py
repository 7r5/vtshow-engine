"""La Biblia por capas: armado del contexto por turno y reglas de cada línea."""
import json
import textwrap

import pytest

from vtshow.errores import Rechazado
from vtshow.nucleo import cerebro
from vtshow.nucleo.app import Nucleo
from vtshow.nucleo.eventos import Evento, procesar
from vtshow.personajes import validar
from vtshow.reloj import MINUTO

from conftest import RAIZ, Mundo, chat, en_vivo


def escribir(ruta, texto):
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(textwrap.dedent(texto).lstrip("\n"), encoding="utf-8")


@pytest.fixture
def con_biblia(datos, personajes_dir, reloj):
    """Pixela con módulos, tarjetas, ejemplos y personalidad pública de prueba (en lugar de los reales)."""
    import shutil
    b = personajes_dir / "pixela" / "biblia"
    shutil.rmtree(b / "modulos", ignore_errors=True)
    (b / "gustos.md").unlink(missing_ok=True)
    escribir(b / "personalidad_publica.md", "PERSONALIDAD PÚBLICA: la misma en todos los canales.")
    escribir(b / "modulos" / "juego.md", "<!-- tags: juego, valorant, lol -->\nCuando juega: narra la partida.")
    escribir(b / "modulos" / "humor.md", "<!-- tags: chiste, humor negro -->\nHumor negro seco sobre ella.")
    escribir(b / "modulos" / "vida.md", "<!-- tags: puebla, maquila -->\nSu lore cotidiano.")
    escribir(b / "modulos" / "vocabulario.md", "<!-- tags: o sea, tipo -->\nMuletillas.")
    escribir(b / "tarjetas.yaml", """
        tarjetas:
          - codigo: T05
            nombre: humor negro
            disparadores: {tags: [chiste, humor negro]}
            como: "Humor negro seco y plano, sobre ella."
            tono: seco
            no_hace: "No se burla de tragedias reales."
            frecuencia: {max_por_sesion: 2, min_entre_min: 5}
          - codigo: T06
            nombre: tema serio
            disparadores: {tags: [me corrieron, estoy mal]}
            como: "Se pone linda y clara; el humor se apaga."
    """)
    (b / "ejemplos_oro.json").write_text(json.dumps([
        {"tags": ["chiste"], "situacion": "le piden un chiste", "respuesta": "Mi chiste es mi quincena."},
        {"tags": ["valorant", "juego"], "situacion": "habla de Valorant", "respuesta": "Yo de support, como en la vida."},
        {"tags": ["puebla"], "situacion": "preguntan de dónde es", "respuesta": "Armada en Puebla, con garantía vencida."},
    ], ensure_ascii=False), encoding="utf-8")
    n = Nucleo(datos=datos, personajes_dir=personajes_dir, reloj=reloj)
    p = n.alta_personaje("pixela")
    en_vivo(p, reloj)
    return p


def proponer(p, texto, **kw):
    proponer.n = getattr(proponer, "n", 0) + 1
    if "atiende" not in kw and "tema_id" not in kw:
        kw["atiende"] = [chat(p, f"fan{proponer.n}", f"mensaje {proponer.n}")["interaccion_id"]]
    return cerebro.proponer(p, texto=texto, clave=f"b{proponer.n}", **kw)


def decir_y_cerrar(p, reloj):
    Mundo(p, reloj).vaciar()


# ── las capas ─────────────────────────────────────────────────────

def test_el_nucleo_de_pixela_trae_las_reglas_de_ambas_copias():
    texto = (RAIZ / "personajes" / "pixela" / "biblia" / "canon_core.md").read_text(encoding="utf-8")
    assert "LOS CHEERS SON UN EVENTO" in texto and "LAS PRUEBAS NUNCA TERMINAN" in texto
    assert "FORMATO DE SALIDA (OBLIGATORIO)" in texto


def test_las_capas_fijas_van_en_orden_de_autoridad(con_biblia):
    capas = [c["nombre"] for c in cerebro.contexto(con_biblia)["capas"]]
    assert capas == ["personalidad_publica.md", "canon_core.md"]


def test_cada_turno_recibe_su_tarjeta_dos_modulos_y_tres_ejemplos(con_biblia):
    iid = chat(con_biblia, "ana", "cuéntame un chiste de valorant, de humor negro")["interaccion_id"]
    ctx = cerebro.contexto(con_biblia)
    sit = ctx["situacion"]
    assert sit["mensaje_id"] == iid
    assert sit["tarjeta"]["codigo"] == "T05"
    assert {m["nombre"] for m in sit["modulos"]} == {"humor.md", "juego.md"}
    assert len(sit["ejemplos"]) == 2
    assert "Mi chiste es mi quincena." in [e["respuesta"] for e in sit["ejemplos"]]


def test_un_modulo_solo_llega_si_su_tema_sale(con_biblia):
    chat(con_biblia, "ana", "hola, ¿cómo están?")
    sit = cerebro.contexto(con_biblia)["situacion"]
    assert sit["modulos"] == [] and sit["ejemplos"] == []


def test_lo_que_sigue_en_el_show_va_en_el_contexto(con_biblia, reloj):
    from conftest import cancion_en_fila
    cancion_en_fila(con_biblia, reloj, "Amor eterno")
    assert any(c.get("cancion", "").startswith("Amor eterno") for c in cerebro.contexto(con_biblia)["cola"])


def test_un_emote_no_es_texto(con_biblia):
    procesar(con_biblia, Evento("twitch", "chat", "e1", "tw-ana", "ana", texto="TwitchConHYPE",
                                datos={"es_emote": True}))
    m = cerebro.contexto(con_biblia)["mensajes"][0]
    assert m["es_emote"] and "reacción" in m["nota"]
    assert cerebro.contexto(con_biblia)["situacion"] is None


def test_un_emote_nunca_se_toma_como_pedido_de_cancion(con_biblia):
    r = procesar(con_biblia, Evento("twitch", "chat", "e2", "tw-ana", "ana", texto="!cancion Kappa",
                                    datos={"es_emote": True}))
    assert "pedido_id" not in r and con_biblia.db.valor("SELECT COUNT(*) FROM pedidos_cancion") == 0


# ── reglas duras ──────────────────────────────────────────────────

def test_una_linea_larga_se_rechaza_salvo_el_saludo_sonidero(con_biblia):
    larga = "o sea " * 50
    with pytest.raises(Rechazado) as e:
        proponer(con_biblia, larga)
    assert e.value.codigo == "larga"
    assert proponer(con_biblia, larga, emocion="sonidera")


@pytest.mark.parametrize("texto", ["- una lista\n- de cosas", "esto es **negrita**", "jaja 😂"])
def test_lo_hablado_va_sin_markdown_ni_emojis(con_biblia, texto):
    with pytest.raises(Rechazado) as e:
        proponer(con_biblia, texto)
    assert e.value.codigo == "formato"


def test_la_emocion_debe_existir(con_biblia):
    with pytest.raises(Rechazado) as e:
        proponer(con_biblia, "Hola, chat", emocion="eufórica")
    assert e.value.codigo == "emocion_invalida"


def test_lo_que_se_parece_demasiado_a_lo_dicho_se_rechaza(con_biblia, reloj):
    proponer(con_biblia, "No manches, mi quincena ya se fue y apenas es martes.")
    decir_y_cerrar(con_biblia, reloj)
    with pytest.raises(Rechazado) as e:
        proponer(con_biblia, "No manches, mi quincena ya se fue y apenas es lunes.")
    assert e.value.codigo == "repetida"


def test_la_frecuencia_de_cada_tarjeta_se_cumple_en_codigo(con_biblia, reloj):
    proponer(con_biblia, "Mi existencia es un error 404 con patas.", tarjeta="T05")
    with pytest.raises(Rechazado) as e:
        proponer(con_biblia, "Me armaron con piezas de un microondas.", tarjeta="T05")
    assert e.value.codigo == "frecuencia_tarjeta" and "5 min" in e.value.detalle
    reloj.avanzar(6 * MINUTO)
    proponer(con_biblia, "Me armaron con piezas de un microondas.", tarjeta="T05")
    reloj.avanzar(6 * MINUTO)
    with pytest.raises(Rechazado) as e:
        proponer(con_biblia, "Mi garantía venció antes de que me encendieran.", tarjeta="T05")
    assert "2 veces" in e.value.detalle


def test_una_tarjeta_que_no_existe_se_rechaza(con_biblia):
    with pytest.raises(Rechazado) as e:
        proponer(con_biblia, "Hola", tarjeta="T99")
    assert e.value.codigo == "tarjeta_desconocida"


# ── estilo: se regenera una vez ───────────────────────────────────

def test_el_relleno_se_regenera_una_vez_y_luego_pasa_anotado(con_biblia):
    iid = chat(con_biblia, "ana", "opino que el ska es lo mejor")["interaccion_id"]
    texto = "Qué interesante, cada quien su opinión."
    with pytest.raises(Rechazado) as e:
        cerebro.proponer(con_biblia, texto=texto, clave="r1", atiende=[iid])
    assert e.value.codigo == "estilo" and "relleno" in e.value.detalle
    tid = cerebro.proponer(con_biblia, texto=texto, clave="r1", atiende=[iid], intento=2)
    assert con_biblia.fila.detalle(tid)["payload"]["fallas_estilo"] == ["relleno genérico"]


@pytest.mark.parametrize("texto, falla", [
    ("Está bien padre tu idea.", True),
    ("Qué chido.", True),
    ("Mi vecino es padre de dos niños.", False),
])
def test_el_slang_de_aprobacion_y_su_excepcion(con_biblia, texto, falla):
    if falla:
        with pytest.raises(Rechazado) as e:
            proponer(con_biblia, texto)
        assert e.value.codigo == "estilo"
    else:
        assert proponer(con_biblia, texto)


def test_la_tercera_pregunta_seguida_es_falla(con_biblia, reloj):
    """Con la misma persona (ya saludada), para que ningún saludo corte la racha."""
    def de_ana(texto):
        return [chat(con_biblia, "ana", texto)["interaccion_id"]]
    de_ana("hola")
    decir_y_cerrar(con_biblia, reloj)
    proponer(con_biblia, "¿Y ustedes qué cenaron hoy?", atiende=de_ana("ya cené"))
    decir_y_cerrar(con_biblia, reloj)
    proponer(con_biblia, "¿Alguien más trabaja mañana temprano?", atiende=de_ana("mañana chambeo"))
    decir_y_cerrar(con_biblia, reloj)
    with pytest.raises(Rechazado) as e:
        proponer(con_biblia, "¿Quién se va a desvelar conmigo?", atiende=de_ana("yo me desvelo"))
    assert "pregunta número 3" in e.value.detalle


def test_sin_chistes_de_pobreza_cuando_alguien_esta_mal(con_biblia):
    iid = chat(con_biblia, "ana", "estoy mal, me corrieron del trabajo")["interaccion_id"]
    assert cerebro.contexto(con_biblia)["mensajes"][0]["ambiente"] == "serio"
    with pytest.raises(Rechazado) as e:
        cerebro.proponer(con_biblia, texto="Uy, bienvenida al club de la quincena vacía.", clave="s1", atiende=[iid])
    assert "ambiente serio" in e.value.detalle
    assert cerebro.proponer(con_biblia, texto="Ana, lo siento mucho. Aquí estamos contigo.", clave="s2", atiende=[iid])


# ── emociones y filtros de voz ────────────────────────────────────

def test_el_candado_de_filtros_degrada_la_voz_robotica_si_llega_pronto(con_biblia, reloj):
    a = proponer(con_biblia, "Bip. Reiniciando sarcasmo.", emocion="cibernetica")
    assert con_biblia.fila.detalle(a)["payload"]["filtro"] == "robotico"
    decir_y_cerrar(con_biblia, reloj)
    b = proponer(con_biblia, "Error de sistema: demasiada belleza.", emocion="cibernetica")
    pl = con_biblia.fila.detalle(b)["payload"]
    assert pl["emocion"] == "pensando" and pl["filtro"] is None and "degradada" in pl["candado"]
    decir_y_cerrar(con_biblia, reloj)
    distintas = ["Hoy me tocó lavar trastes con un brazo prestado.", "La renta subió y yo sigo en beta.",
                 "Mi jefe era una impresora y aun así me corrió.", "Puebla me armó, la vida me desarmó.",
                 "Si me ven lenta es que estoy cargando al catorce por ciento.", "Hoy cené aire con sal.",
                 "Mi fondo de retiro es una caja de zapatos con plumón.", "El chat de hoy viene fino.",
                 "Ya me actualicé y sigo igual de torpe.", "Prometo no trabarme en los próximos tres segundos.",
                 "Se me zafó el brazo, ahorita lo atornillo.", "Ese emote me dio más ánimo que mi quincena."]
    for texto in distintas:
        proponer(con_biblia, texto)
        decir_y_cerrar(con_biblia, reloj)
    c = proponer(con_biblia, "Bip bop, otra vez robot.", emocion="cibernetica")
    assert con_biblia.fila.detalle(c)["payload"]["filtro"] == "robotico"


def test_sonidera_no_se_degrada(con_biblia, reloj):
    proponer(con_biblia, "Bip. Modo robot.", emocion="cibernetica")
    decir_y_cerrar(con_biblia, reloj)
    t = proponer(con_biblia, "Saludos hasta Iztapalapa.", emocion="sonidera")
    assert con_biblia.fila.detalle(t)["payload"]["filtro"] == "grave_eco"


def test_la_emocion_llega_al_avatar_y_el_filtro_a_la_voz(con_biblia, reloj):
    proponer(con_biblia, "Bip. Reiniciando sarcasmo.", emocion="cibernetica")
    m = Mundo(con_biblia, reloj)
    m.vaciar()
    audio = next(a for a in m.voz.registro if a.texto == "Bip. Reiniciando sarcasmo.")
    # «cibernetica» es un efecto de voz: la voz va robótica y la cara es el estado real «pensando».
    assert audio.filtro == "robotico" and m.avatar.historial[-1] == "pensando"


def test_al_avatar_solo_llegan_estados_reales_del_modelo(con_biblia, reloj):
    """Ninguna emoción llega cruda al avatar: o es un estado del modelo o se traduce (y si no, la base)."""
    avatar = con_biblia.paquete.avatar
    for emocion in con_biblia.paquete.biblia.emociones.validas:
        assert avatar.estado_de(emocion) in avatar.estados, emocion
    assert avatar.estado_de("neutral") == "feliz", "«normal/neutral» ya no existe en el modelo: es la base"
    assert avatar.estado_de("pensando2") == "pensando 2" and avatar.estado_de("leyendo") == "leyendo chat"
    assert avatar.estado_de("no-existe") == avatar.base
    for texto, emo in [("Ay, qué susto.", "sorprendida"), ("Déjame ver el chat.", "leyendo"),
                       ("Mmm, rico elote.", "comiendo_elote")]:
        proponer(con_biblia, texto, emocion=emo)
    m = Mundo(con_biblia, reloj)
    m.vaciar()
    assert set(m.avatar.historial) - {"neutral"} <= set(avatar.estados)
    assert {"sorpresa", "leyendo chat", "comiendo elote"} <= set(m.avatar.historial)


def test_saludos_y_alertas_llevan_su_emocion(con_biblia):
    chat(con_biblia, "ana", "hola")
    saludo = con_biblia.db.uno("SELECT payload FROM tareas WHERE tipo = 'saludo'")
    payload = json.loads(saludo["payload"])
    assert payload["emocion"] == "saludando" and payload["expresion"] == "saludo"


# ── bits y follows: son eventos ───────────────────────────────────

def test_los_bits_son_un_evento_que_se_agradece_por_nombre(con_biblia):
    r = procesar(con_biblia, Evento("twitch", "bits", "b1", "tw-ana", "ana", texto="cheer100", datos={"cantidad": 100}))
    t = con_biblia.fila.detalle(r["tarea_id"])
    assert t["prioridad"] == 0 and "ana" in t["texto"] and "100 bits" in t["texto"]
    assert "cheer100" not in t["texto"]


def test_un_follow_es_una_alerta_normal(con_biblia):
    r = procesar(con_biblia, Evento("twitch", "follow", "f1", "tw-ana", "ana"))
    t = con_biblia.fila.detalle(r["tarea_id"])
    assert t["prioridad"] == 3 and t["texto"].startswith("ana, ¡gracias por el follow!")


# ── transparencia técnica sí; lo de adentro no ────────────────────

def test_puede_hablar_de_como_funciona_pero_no_de_que_la_mueve(con_biblia):
    assert proponer(con_biblia, "Pienso con un LLM y mi voz sale de un modelo, así de sencillo.")
    with pytest.raises(Rechazado) as e:
        proponer(con_biblia, "Por dentro soy Meta Muse.")
    assert e.value.codigo == "filtro_salida"


# ── la Biblia de ejemplo viene completa, sin relleno (#45) ───────

def test_la_biblia_de_ejemplo_no_trae_texto_de_relleno():
    """Pixela es la plantilla de los personajes nuevos: nada de marcadores genéricos."""
    biblia = RAIZ / "personajes" / "pixela" / "biblia"
    relleno = ("situación de ejemplo", "situacion de ejemplo", "respuesta de ejemplo",
               "guía breve de ejemplo", "ejemplo de respuesta breve")
    for ruta in sorted(biblia.rglob("*")):
        if ruta.is_file() and ruta.suffix in {".md", ".yaml", ".json"}:
            texto = ruta.read_text(encoding="utf-8").lower()
            for marca in relleno:
                assert marca not in texto, f"{ruta.relative_to(RAIZ)} trae relleno: «{marca}»"


def test_las_tarjetas_de_ejemplo_son_situaciones_de_verdad():
    import yaml
    ruta = RAIZ / "personajes" / "pixela" / "biblia" / "tarjetas.yaml"
    tarjetas = yaml.safe_load(ruta.read_text(encoding="utf-8"))["tarjetas"]
    assert len(tarjetas) >= 20
    for t in tarjetas:
        assert "de ejemplo" not in t["nombre"], t["codigo"]
        assert len(t["como"]) >= 40, t["codigo"]
        assert t.get("ejemplos"), f"{t['codigo']} no trae ejemplo de oro"
        assert all("de ejemplo" not in e for e in t["ejemplos"]), t["codigo"]


def test_los_ejemplos_de_oro_de_pixela_son_lineas_de_verdad():
    ruta = RAIZ / "personajes" / "pixela" / "biblia" / "ejemplos_oro.json"
    ejemplos = json.loads(ruta.read_text(encoding="utf-8"))
    assert len(ejemplos) >= 15
    respuestas = [e["respuesta"] for e in ejemplos]
    assert len(set(respuestas)) == len(respuestas), "cada ejemplo dice algo distinto"
    for e in ejemplos:
        assert "de ejemplo" not in e["situacion"] and len(e["respuesta"]) >= 20, e["situacion"]


def test_los_nombres_de_escena_de_pixela_son_los_de_su_coleccion():
    import yaml
    base = RAIZ / "personajes" / "pixela"
    logicas = yaml.safe_load((base / "escenas.yaml").read_text(encoding="utf-8"))["escenas"]
    coleccion = yaml.safe_load((base / "escenas" / "escenario.yaml").read_text(encoding="utf-8"))
    reales = {e["nombre"] for e in coleccion["escenas"]}
    assert set(logicas.values()) == reales


# ── validación del paquete ────────────────────────────────────────

def test_validar_detecta_emocion_sin_expresion(personajes_dir):
    ruta = personajes_dir / "pixela" / "avatar.yaml"
    ruta.write_text(ruta.read_text(encoding="utf-8").replace("  cibernetica: pensando\n", ""), encoding="utf-8")
    assert any("cibernetica" in x for x in validar(personajes_dir / "pixela"))


def test_validar_detecta_emocion_que_apunta_a_un_estado_inexistente(personajes_dir):
    ruta = personajes_dir / "pixela" / "avatar.yaml"
    ruta.write_text(ruta.read_text(encoding="utf-8").replace("leyendo: leyendo chat", "leyendo: leyendo"),
                    encoding="utf-8")
    assert any("leyendo → leyendo" in x for x in validar(personajes_dir / "pixela"))


def test_validar_detecta_modulo_sin_etiquetas(personajes_dir):
    escribir(personajes_dir / "pixela" / "biblia" / "modulos" / "suelto.md", "Sin etiquetas.")
    assert any("sin etiquetas" in x for x in validar(personajes_dir / "pixela"))


def test_validar_exige_el_nucleo(personajes_dir):
    (personajes_dir / "pixela" / "biblia" / "canon_core.md").unlink()
    assert any("canon_core.md" in x for x in validar(personajes_dir / "pixela"))


# ── reglas del manager (2026-12-16) ───────────────────────────────

def test_al_manager_se_le_dice_manager(p, reloj):
    en_vivo(p, reloj)
    r = procesar(p, Evento("twitch", "chat", "m1", "tw-123", "7r5gg", texto="¿cómo vamos?"))
    persona = p.comunidad.persona(r["persona_id"])
    assert persona["rol"] == "manager" and persona["nombre_publico"] == "manager"
    saludo = p.db.valor("SELECT texto FROM tareas WHERE tipo = 'saludo'")
    assert "manager" in saludo and "7r5gg" not in saludo
    assert cerebro.contexto(p)["mensajes"][0]["nombre"] == "manager"


def test_una_sub_a_media_cancion_va_justo_despues_del_comentario(p, reloj):
    """Nada corta el canto; al terminar: comentario corto de la canción y en seguida «gracias por la sub»."""
    from conftest import cancion_en_fila
    m = Mundo(p, reloj)
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj, "Amor eterno")
    reloj.en(reloj.ahora() + 60_000, lambda: procesar(p, Evento("twitch", "sub", "s9", "tw-ana", "ana")))
    m.vaciar()
    claves = [a.clave for a in m.voz.registro]
    sub = p.db.valor("SELECT id FROM tareas WHERE tipo = 'alerta'")
    ultimo = p.db.valor("SELECT MAX(n) FROM pasos WHERE tarea_id = ?", (tid,))
    comentario = claves.index(f"t{tid}p{ultimo}")
    gracias = next(i for i, c in enumerate(claves) if c.startswith(f"t{sub}"))
    assert gracias == comentario + 1, "lo siguiente al comentario es el agradecimiento"
    assert "ana" in m.voz.registro[gracias].texto
    assert len(m.voz.registro[comentario].texto) <= 90, "el comentario es corto"
    fin_del_canto = max(t for t, n in m.escena.historial if n == "EN VIVO")
    assert m.voz.registro[comentario].inicio >= fin_del_canto, "no se cortó el canto"
    assert not any(a.cortado for a in m.voz.registro)
    assert p.fila.detalle(tid)["estado"] == "hecha"


def test_una_sub_no_corta_la_frase_en_curso(p, reloj):
    m = Mundo(p, reloj)
    en_vivo(p, reloj)
    p.fila.encolar(tipo="linea", prioridad=5, origen="cerebro", clave="larga",
                   texto="Esta es una frase bastante larga que Pixela está diciendo con toda calma al chat.")
    reloj.en(reloj.ahora() + 1_500, lambda: procesar(p, Evento("twitch", "sub", "s8", "tw-ana", "ana")))
    m.vaciar()
    frase, *_ = m.voz.registro
    gracias = next(a for a in m.voz.registro if "gracias por la sub" in a.texto)
    assert not frase.cortado and gracias.inicio >= frase.fin and gracias.inicio - frase.fin < 2_000


def test_si_la_cancion_se_corta_no_hay_comentario(p, reloj):
    from conftest import cancion_en_fila
    m = Mundo(p, reloj)
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj)
    reloj.en(reloj.ahora() + 40_000, lambda: p.app.comandos["pixela"].recibir(clave="salta", comando="saltar_cancion"))
    m.vaciar()
    ultimo = p.db.valor("SELECT MAX(n) FROM pasos WHERE tarea_id = ?", (tid,))
    assert f"t{tid}p{ultimo}" not in [a.clave for a in m.voz.registro]
    assert p.db.valor("SELECT estado FROM redacciones WHERE clave LIKE ?", ("%#2",)) == "obsoleta"
