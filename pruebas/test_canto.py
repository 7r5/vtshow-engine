"""Canto: el plan (letra, expresiones por género, balanceo, voz guía) y su ejecución verificada.

Reglas del manager que se prueban aquí:
- la voz guía solo mueve la boca: si sale al aire, la canción se corta en ese momento;
- la canción nunca vuelve a empezar (ni tras una caída, ni si algo falla a la mitad);
- al terminar: «terminó» sostenido 2 s, sin letra ni guía, y la cara feliz;
- sin género no se inventa uno: rotación general y aviso de «pendiente de género».
"""
import json

import pytest

from vtshow.errores import InvarianteRota
from vtshow.nucleo import canto, pedidos
from vtshow.reloj import MINUTO, SEGUNDO

from conftest import Mundo, cancion_en_fila, en_vivo, letra_de_prueba, pasar_gracia

RANCHERA = {"charro sentida", "charro alegre", "texana ranchera", "charro grito"}
CUMBIA = {"cumbia sabrosa", "cumbia wepa", "cumbia pañuelo"}
SIN_SOMBRERO = {"cantando dulce", "cantando sentida", "cantando con energia"}


def tarea_de(p, cid):
    return p.db.valor("SELECT id FROM tareas WHERE cancion_id = ?", (cid,))


def cid_de(p, tid):
    return p.db.valor("SELECT cancion_id FROM tareas WHERE id = ?", (tid,))


def paso_cantar(p, tid):
    return p.db.uno("SELECT * FROM pasos WHERE tarea_id = ? AND tipo = 'cantar'", (tid,))


def alarmas(p, fuente=None):
    sql = "SELECT fuente, severidad, mensaje FROM alarmas" + (" WHERE fuente = ?" if fuente else "")
    return [dict(a) for a in p.db.todos(sql, (fuente,) if fuente else ())]


# ── el plan ───────────────────────────────────────────────────────

def test_el_plan_trae_todo_lo_que_va_a_pasar(p, reloj):
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj, duracion_ms=3 * MINUTO)
    plan = json.loads(paso_cantar(p, tid)["parametros"])["plan"]
    assert plan["mezcla"] and plan["guia"] and plan["boca_por"] == "guia"
    assert plan["guia_adelanto_ms"] == 630, "el −0.63 s del canto en vivo, un solo valor global"
    assert len(plan["letra"]) == 6 and [x["n"] for x in plan["letra"]] == list(range(1, 7))
    assert plan["balanceo"]["bpm"] == 96.0 and plan["balanceo"]["desfase_ms"] == 120
    assert plan["expresion_final"] == "feliz" and plan["fin_sostenido_ms"] == 2 * SEGUNDO
    caras = plan["expresiones"]
    assert {c["expresion"] for c in caras} <= RANCHERA, "ranchera: charro y texana"
    assert all(b["desde_ms"] - a["desde_ms"] >= 14 * SEGUNDO for a, b in zip(caras, caras[1:]))
    assert all(a["expresion"] != b["expresion"] for a, b in zip(caras, caras[1:])), "nunca la misma cara seguida"
    assert set(plan["balanceo"]["perfiles"]) == {c["expresion"] for c in caras}
    assert canto.plan(p, cid_de(p, tid)) == plan, "el plan es determinista"


def test_el_balanceo_de_pixela_va_a_la_mitad_confirmada_por_el_manager(p):
    """#56 (veredicto del manager, 2026-12-21): el pulso de las canciones lentas es el LENTO («Amor eterno»
    ~87–88, «Corazón partío» ~76–80; el doble queda descartado) y el balanceo va dividido entre 2: la
    referencia es 0.5 vaivenes por tiempo — un vaivén completo cada dos golpes, el valor que ya traían
    «cantando dulce» y «cantando sentida». Los valores portados del canto en vivo hacían el vaivén al doble
    de frecuencia (pendiente 8 de docs/decisiones.md): si alguien los repone, esta prueba es la que salta."""
    bal = p.paquete.canto.balanceo
    assert bal["por_defecto"].golpes_por_tiempo == 0.5, "la referencia confirmada: un vaivén cada dos golpes"
    assert bal["cantando dulce"].golpes_por_tiempo == 0.5 and bal["cantando sentida"].golpes_por_tiempo == 0.5
    assert bal["metalera grito"].golpes_por_tiempo == 1 and bal["rockera cuernos"].golpes_por_tiempo == 1, \
        "las de energía iban a 2 vaivenes por tiempo: a la mitad quedan en 1"
    assert all(perfil.golpes_por_tiempo <= 1 for perfil in bal.values()), "ningún perfil pasa de un vaivén por tiempo"


@pytest.mark.parametrize("genero, esperadas", [
    ("Corrido tumbado", {"texana corrido", "texana fiesta"}),
    ("CUMBIA sonidera", CUMBIA),
    ("Rock en español", {"rockera cool", "rockera cuernos"}),
])
def test_el_genero_se_reconoce_por_sus_alias(p, reloj, genero, esperadas):
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj, genero=genero)
    plan = json.loads(paso_cantar(p, tid)["parametros"])["plan"]
    assert {c["expresion"] for c in plan["expresiones"]} <= esperadas


def test_sin_genero_no_se_inventa_uno(p, reloj):
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj, genero=None)
    plan = json.loads(paso_cantar(p, tid)["parametros"])["plan"]
    assert {c["expresion"] for c in plan["expresiones"]} <= SIN_SOMBRERO
    assert any("pendiente de género" in a["mensaje"] for a in alarmas(p, "canto"))


def test_los_tramos_cambian_la_rotacion_a_media_cancion(p, reloj):
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj, duracion_ms=4 * MINUTO, genero="rock",
                          tramos=[{"desde_ms": 2 * MINUTO, "genero": "cumbia"}])
    caras = json.loads(paso_cantar(p, tid)["parametros"])["plan"]["expresiones"]
    antes = {c["expresion"] for c in caras if c["desde_ms"] < 2 * MINUTO}
    despues = {c["expresion"] for c in caras if c["desde_ms"] >= 2 * MINUTO}
    assert antes <= {"rockera cool", "rockera cuernos"} and despues <= CUMBIA and despues
    assert any(c["desde_ms"] == 2 * MINUTO for c in caras), "la cara cambia justo al cruzar el tramo"


def test_lo_que_falta_se_avisa_y_se_canta_igual(p, reloj):
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj, completa=False)
    plan = json.loads(paso_cantar(p, tid)["parametros"])["plan"]
    assert plan["boca_por"] == "mezcla" and plan["balanceo"] is None and plan["letra"] == []
    mensajes = " | ".join(a["mensaje"] for a in alarmas(p, "canto"))
    for falta in ("sin voz guía", "sin letra", "sin BPM", "pendiente de género"):
        assert falta in mensajes
    m = Mundo(p, reloj)
    pasar_gracia(p, reloj)
    m.vaciar()
    assert p.fila.detalle(tid)["estado"] == "hecha"


def test_la_letra_va_en_orden_y_dentro_de_la_cancion(p, reloj):
    pid = pedidos.desde_manager(p, titulo="Desordenada", artista="Alguien", url=None, cuando="ya", comando_id=None)
    cid = p.db.valor("SELECT cancion_id FROM pedidos_cancion WHERE id = ?", (pid,))
    letra = [{"inicio_ms": 20_000, "fin_ms": 25_000, "texto": "segunda"},
             {"inicio_ms": 10_000, "fin_ms": 15_000, "texto": "primera"}]
    with pytest.raises(InvarianteRota) as e:
        pedidos.cancion_lista(p, cid, archivo_ref="c.mp3", sha256="a" * 64, duracion_ms=MINUTO, letra=letra)
    assert e.value.codigo == "letra_en_orden"
    larga = [{"inicio_ms": 10_000, "fin_ms": 2 * MINUTO, "texto": "más larga que la canción"}]
    with pytest.raises(InvarianteRota):
        pedidos.cancion_lista(p, cid, archivo_ref="c.mp3", sha256="a" * 64, duracion_ms=MINUTO, letra=larga)
    assert p.db.valor("SELECT estado FROM canciones WHERE id = ?", (cid,)) != "lista", "nada a medias"


def test_la_cocina_no_entrega_voz_guia_sin_su_hash(nucleo, p, reloj):
    en_vivo(p, reloj)
    pid = pedidos.desde_manager(p, titulo="Con guía", artista="Alguien", url=None, cuando="ya", comando_id=None)
    t = nucleo.anfitrion.cocina_tomar("pc")
    with pytest.raises(InvarianteRota) as e:
        nucleo.cocina_resultado(t["id"], "pc", ok=True, archivo_ref="c.mp3", sha256="b" * 64, duracion_ms=MINUTO,
                                guia_ref="c-guia.wav")
    assert e.value.codigo == "cocina_guia_sin_sha"
    r = nucleo.cocina_resultado(t["id"], "pc", ok=True, archivo_ref="c.mp3", sha256="b" * 64, duracion_ms=MINUTO,
                                guia_ref="c-guia.wav", guia_sha256="d" * 64, genero="cumbia",
                                letra=letra_de_prueba(MINUTO, 3))
    resultado = json.loads(r["resultado"]) if isinstance(r["resultado"], str) else r["resultado"]
    assert resultado["guia"] and resultado["genero"] == "cumbia" and resultado["lineas_de_letra"] == 3
    assert p.db.valor("SELECT estado FROM pedidos_cancion WHERE id = ?", (pid,)) == "lista"


def test_una_receta_que_canta_necesita_cancion(p, reloj):
    en_vivo(p, reloj)
    with pytest.raises(InvarianteRota) as e:
        p.encolar_receta("cancion", tipo="cancion", prioridad=3, clave="sin-cancion",
                         variables={"titulo": "X", "artista": "Y", "nombre": "ana", "archivo": "x.mp3"})
    assert e.value.codigo == "cantar_sin_cancion"


# ── cantar de verdad ──────────────────────────────────────────────

def test_canta_completa_con_letra_caras_y_cierre(p, reloj):
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj, duracion_ms=3 * MINUTO)
    m = Mundo(p, reloj)
    pasar_gracia(p, reloj)
    m.vaciar()
    assert p.fila.detalle(tid)["estado"] == "hecha"
    paso = paso_cantar(p, tid)
    ev = json.loads(paso["verificacion"])
    assert ev["canto"] == "terminado" and ev["guia_al_aire"] is False
    assert ev["lineas_mostradas"] == ev["lineas_de_letra"] == 6, "cada línea de la letra salió en pantalla"
    plan = json.loads(paso["parametros"])["plan"]
    assert ev["cambios_expresion"] == len(plan["expresiones"])
    cantando = [x for x in m.avatar.historial if x in RANCHERA]
    assert cantando and set(cantando) <= RANCHERA
    assert ev["expresion_final"] == "feliz" and m.avatar.actual() == "feliz"
    assert m.escena.canto_limpio() and m.escena.actual() == "EN VIVO"
    assert p.db.valor("SELECT estado FROM pedidos_cancion") == "cantada"


def test_si_la_voz_guia_sale_al_aire_se_corta_ya(p, reloj):
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj)
    m = Mundo(p, reloj, guia_al_aire=True)
    pasar_gracia(p, reloj)
    inicio = reloj.ahora()
    m.vaciar()
    assert p.fila.detalle(tid)["estado"] == "fallida"
    k = paso_cantar(p, tid)["n"]
    assert m.escena.veces_reproducido(f"t{tid}p{k}") == 1, "no se reintenta: sería cantar otra vez"
    assert reloj.ahora() - inicio < MINUTO, "se corta en el momento, no al final"
    assert any(a["severidad"] == "critica" and "voz guía" in a["mensaje"] for a in alarmas(p))
    assert m.escena.canto_limpio() and m.escena.actual() == "EN VIVO"
    assert m.avatar.actual() == "feliz", "cortada por la guía: tampoco se queda cantando"


def test_si_la_cancion_deja_de_sonar_no_vuelve_a_empezar(p, reloj):
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj, duracion_ms=3 * MINUTO)
    m = Mundo(p, reloj)
    pasar_gracia(p, reloj)
    cortar_en = reloj.ahora() + MINUTO
    original = m.escena.canto_estado

    def estado(clave):
        if reloj.ahora() >= cortar_en:
            m.escena.detener_medio()    # alguien la detuvo en OBS
        return original(clave)

    m.escena.canto_estado = estado
    m.vaciar()
    assert p.fila.detalle(tid)["estado"] == "fallida"
    assert m.escena.veces_reproducido(f"t{tid}p{paso_cantar(p, tid)['n']}") == 1
    assert any("dejó de sonar" in a["mensaje"] for a in alarmas(p))
    assert m.escena.actual() == "EN VIVO"


def test_el_cierre_se_verifica(p, reloj):
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj)
    m = Mundo(p, reloj, cierre_rebelde=True)
    pasar_gracia(p, reloj)
    m.vaciar()
    assert p.fila.detalle(tid)["estado"] == "fallida"
    assert any(a["severidad"] == "critica" and "cerrar el canto" in a["mensaje"] for a in alarmas(p))


def test_el_balanceo_fuera_de_ritmo_avisa_una_vez_y_sigue(p, reloj):
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj)
    m = Mundo(p, reloj, deriva_ms=150)
    pasar_gracia(p, reloj)
    m.vaciar()
    assert p.fila.detalle(tid)["estado"] == "hecha"
    avisos = [a for a in alarmas(p) if "fuera del ritmo" in a["mensaje"]]
    assert len(avisos) == 1 and avisos[0]["severidad"] == "aviso"
    assert json.loads(paso_cantar(p, tid)["verificacion"])["deriva_max_ms"] == 150


@pytest.mark.parametrize("deriva, avisa", [(0, False), (79, False), (80, False), (-80, False), (81, True), (-81, True), (150, True)])
def test_la_regla_de_los_80_ms_es_exacta_con_un_reloj_falso(p, reloj, deriva, avisa):
    """#126: la regla del balanceo (más de 80 ms de deriva, en cualquier sentido, avisa; 80 justos no) se prueba con el
    desfase inyectado, sin navegador ni reloj real: así no depende de qué tan cargada vaya la máquina de CI."""
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj)
    m = Mundo(p, reloj, deriva_ms=deriva)
    pasar_gracia(p, reloj)
    m.vaciar()
    assert p.fila.detalle(tid)["estado"] == "hecha"
    avisos = [a for a in alarmas(p) if "fuera del ritmo" in a["mensaje"]]
    assert len(avisos) == (1 if avisa else 0)
    assert json.loads(paso_cantar(p, tid)["verificacion"])["deriva_max_ms"] == abs(deriva)


def test_el_fin_tiene_que_sostenerse(p, reloj):
    """Un «terminó» que dura menos de 2 s (el medio se reinicia) no cierra la canción."""
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj, duracion_ms=MINUTO)
    m = Mundo(p, reloj)
    pasar_gracia(p, reloj)
    original = m.escena.canto_estado
    rebote = {"hecho": False}

    def estado(clave):
        e = original(clave)
        c = m.escena._cantos[clave]
        if e["estado"] == "terminado" and not rebote["hecho"]:
            rebote["hecho"] = True
            fin_falso = reloj.ahora()
            rebote["hasta"] = fin_falso + SEGUNDO
        if rebote.get("hasta") and reloj.ahora() < rebote["hasta"]:
            return e
        if rebote.get("hasta") and not rebote.get("siguio"):
            rebote["siguio"] = True
            c["plan"] = {**c["plan"], "duracion_ms": c["plan"]["duracion_ms"] + 20 * SEGUNDO}  # siguió sonando
            return original(clave)
        return e

    m.escena.canto_estado = estado
    m.vaciar()
    assert p.fila.detalle(tid)["estado"] == "hecha"
    cerrado_en = p.db.valor("SELECT terminado_en FROM pasos WHERE tarea_id = ? AND tipo = 'cantar'", (tid,))
    inicio = p.db.valor("SELECT empezado_en FROM pasos WHERE tarea_id = ? AND tipo = 'cantar'", (tid,))
    assert cerrado_en - inicio >= MINUTO + 20 * SEGUNDO, "no se cerró con el primer «terminó» de 1 s"


def test_al_cambiar_de_tramo_no_repite_la_cara_ni_se_salta_un_cambio(p):
    """rock → metal comparten «rockera cuernos»: al cruzar el tramo no se queda la misma cara 28 s."""
    c = {"id": 1, "duracion_ms": 70 * SEGUNDO, "genero": "rock",
         "tramos": json.dumps([{"desde_ms": 14 * SEGUNDO, "genero": "metal"}])}
    caras = canto.expresiones(p, c)
    assert [x["desde_ms"] for x in caras] == [k * 14 * SEGUNDO for k in range(5)], "un cambio cada 14 s, sin huecos"
    assert all(a["expresion"] != b["expresion"] for a, b in zip(caras, caras[1:]))
    assert caras[0]["genero"] == "rock" and all(x["genero"] == "metal" for x in caras[1:])


def test_la_voz_de_una_receta_llega_al_avatar_como_estado_real(p, reloj):
    """[voz: saludando] en una receta: la voz usa la emoción, el avatar recibe el estado «saludo»."""
    from vtshow.recetas import parsear
    en_vivo(p, reloj)
    p.paquete.recetas["prueba_voz"] = parsear(
        "# Prueba\n\n1. decir: ¡Hola a todos! [voz: saludando]\n2. expresion: sorprendida\n", "prueba_voz")
    tid = p.encolar_receta("prueba_voz", tipo="seccion", prioridad=3, clave="voz-1", variables={})
    m = Mundo(p, reloj)
    m.vaciar()
    assert p.fila.detalle(tid)["estado"] == "hecha"
    assert "saludo" in m.avatar.historial and "sorpresa" in m.avatar.historial
    assert not {"saludando", "sorprendida"} & set(m.avatar.historial)


def test_si_el_manager_corta_la_cancion_queda_todo_limpio(p, reloj):
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj)
    m = Mundo(p, reloj)
    pasar_gracia(p, reloj)
    cortar_en = reloj.ahora() + MINUTO
    original = m.escena.canto_estado

    def estado(clave):
        if reloj.ahora() >= cortar_en and p.fila.detalle(tid)["estado"] == "sonando":
            p.fila.interrumpir(tid, "el manager la cortó")
        return original(clave)

    m.escena.canto_estado = estado
    m.vaciar()
    assert p.fila.detalle(tid)["estado"] == "interrumpida"
    assert m.escena.canto_limpio() and m.escena.actual() == "EN VIVO"
    assert m.escena.canto_estado(f"t{tid}p{paso_cantar(p, tid)['n']}")["estado"] == "desconocido", "ya no suena"
    assert m.avatar.actual() == "feliz", "no se queda con la cara de canto (#175)"


def test_saltar_la_cancion_devuelve_la_cara_de_reposo(nucleo, p, reloj):
    """#175: visto en el pod el 2026-12-22 — al saltarla, EN VIVO volvió pero la cara se quedó cantando."""
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj)
    m = Mundo(p, reloj)
    pasar_gracia(p, reloj)
    saltar_en = reloj.ahora() + MINUTO
    original = m.escena.canto_estado
    pedido = []

    def estado(clave):
        r = original(clave)
        if reloj.ahora() >= saltar_en and not pedido:
            pedido.append(m.avatar.actual())
            hecho = nucleo.comandos["pixela"].recibir(clave="s1", comando="saltar_cancion", args={})
            assert hecho["estado"] == "hecho", hecho
        return r

    m.escena.canto_estado = estado
    m.vaciar()
    assert pedido and pedido[0] in RANCHERA, "la saltaron con la cara de canto puesta"
    assert p.fila.detalle(tid)["estado"] == "interrumpida"
    assert m.escena.actual() == "EN VIVO" and m.escena.canto_limpio()
    assert m.avatar.actual() == "feliz"
    assert not [a for a in alarmas(p) if "cara equivocada" in a["mensaje"]]


def test_si_la_cara_no_vuelve_al_cortar_se_reintenta_y_avisa(p, reloj):
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj)
    m = Mundo(p, reloj)
    pasar_gracia(p, reloj)
    cortar_en = reloj.ahora() + MINUTO
    original = m.escena.canto_estado
    cierres = []
    m.escena.canto_cerrar = lambda final: cierres.append(final)      # la página no obedece

    def estado(clave):
        if reloj.ahora() >= cortar_en and p.fila.detalle(tid)["estado"] == "sonando":
            p.fila.interrumpir(tid, "el manager la cortó")
        return original(clave)

    m.escena.canto_estado = estado
    m.vaciar()
    assert cierres == ["feliz"] * 3, "se insiste tres veces"
    assert m.escena.actual() == "EN VIVO", "la escena vuelve aunque la cara no"
    assert any("cara equivocada" in a["mensaje"] for a in alarmas(p))


def test_el_manager_pone_el_genero_y_se_vuelve_a_planear(nucleo, p, reloj):
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj, genero=None)
    cid = cid_de(p, tid)
    r = nucleo.comandos["pixela"].recibir(clave="g1", comando="genero_cancion", args={"cancion_id": cid, "genero": "Corridos tumbados"})
    assert r["estado"] == "hecho" and r["resultado"]["replaneadas"] == 1
    plan = json.loads(paso_cantar(p, tid)["parametros"])["plan"]
    assert {c["expresion"] for c in plan["expresiones"]} <= {"texana corrido", "texana fiesta"}
    malo = nucleo.comandos["pixela"].recibir(clave="g2", comando="genero_cancion", args={"cancion_id": cid, "genero": "vals"})
    assert malo["estado"] == "rechazado" and "conozco" in malo["resultado"]["detalle"]


def test_el_genero_no_cambia_la_cancion_que_ya_suena(nucleo, p, reloj):
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj, genero=None)
    antes = paso_cantar(p, tid)["parametros"]
    pasar_gracia(p, reloj)
    assert p.fila.tomar("c1")["id"] == tid
    r = nucleo.comandos["pixela"].recibir(clave="g1", comando="genero_cancion", args={"cancion_id": cid_de(p, tid), "genero": "cumbia"})
    assert r["resultado"]["replaneadas"] == 0 and paso_cantar(p, tid)["parametros"] == antes


# ── mientras canta, el chat se contesta por texto ─────────────────

def test_mientras_canta_contesta_por_texto_y_no_lo_repite_en_voz(p, reloj):
    from vtshow.errores import Rechazado
    from vtshow.nucleo import cerebro
    from conftest import chat
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj)
    m = Mundo(p, reloj)
    pasar_gracia(p, reloj)
    visto = {}
    original = m.escena.canto_estado

    def estado(clave):
        e = original(clave)
        if e.get("cursor_ms", 0) > 30 * SEGUNDO and "respuesta" not in visto:
            iid = chat(p, "ana", "qué bonita canción!!")["interaccion_id"]
            ctx = cerebro.contexto(p)
            visto["canto"] = ctx["canto"]
            visto["respuesta"] = cerebro.responder_por_texto(p, texto="¡Gracias, ana! Va con todo el corazón",
                                                             clave="r1", atiende=[iid])
            visto["iid"] = iid
        return e

    m.escena.canto_estado = estado
    m.vaciar()
    assert p.fila.detalle(tid)["estado"] == "hecha"
    assert visto["canto"]["titulo"] == "Prueba" and visto["canto"]["como_responder"] == "por texto, en el chat"
    filas = p.db.todos("SELECT red, origen, texto FROM mensajes_chat WHERE origen = 'cerebro'")
    assert {f["red"] for f in filas} == set(p.paquete.chat.redes) and len(filas) == len(p.paquete.chat.redes)
    assert p.db.valor("SELECT estado_atencion FROM interacciones WHERE id = ?", (visto["iid"],)) == "respondido"
    assert cerebro.contexto(p)["canto"] is None, "ya no está cantando"
    with pytest.raises(Rechazado) as e:
        cerebro.proponer(p, texto="Gracias ana por lo de la canción", clave="v1", atiende=[visto["iid"]])
    assert e.value.codigo == "fuente_invalida", "lo contestado por texto no se repite en voz"


def test_fuera_de_la_cancion_no_se_contesta_por_texto(p, reloj):
    from vtshow.errores import Rechazado
    from vtshow.nucleo import cerebro
    from conftest import chat
    en_vivo(p, reloj)
    iid = chat(p, "ana", "hola, cómo estás")["interaccion_id"]
    with pytest.raises(Rechazado) as e:
        cerebro.responder_por_texto(p, texto="¡Bien!", clave="r1", atiende=[iid])
    assert e.value.codigo == "no_esta_cantando"


@pytest.mark.parametrize("texto, codigo", [
    ("mira esto https://sitio-raro.example/x", "link_no_permitido"),
    ("ja" * 300, "larga"),
])
def test_lo_que_contesta_por_texto_pasa_las_reglas_del_chat(p, reloj, texto, codigo):
    from vtshow.errores import Rechazado
    from vtshow.nucleo import cerebro
    from conftest import chat
    en_vivo(p, reloj)
    cancion_en_fila(p, reloj)
    pasar_gracia(p, reloj)
    tarea = p.fila.tomar("c1")
    p.fila.marcar_sonando(tarea["id"], "c1")
    k = next(x["n"] for x in tarea["pasos"] if x["tipo"] == "cantar")
    for x in tarea["pasos"]:
        if x["n"] < k:
            p.fila.paso_empezar(tarea["id"], x["n"], "c1")
            p.fila.paso_verificar(tarea["id"], x["n"], "c1", {"prueba": True})
    p.fila.paso_empezar(tarea["id"], k, "c1")
    iid = chat(p, "ana", "canta otra!")["interaccion_id"]
    with pytest.raises(Rechazado) as e:
        cerebro.responder_por_texto(p, texto=texto, clave="r1", atiende=[iid])
    assert e.value.codigo == codigo
    assert p.db.valor("SELECT estado_atencion FROM interacciones WHERE id = ?", (iid,)) != "respondido"
