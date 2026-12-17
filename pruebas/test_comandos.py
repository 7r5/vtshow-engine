"""Los comandos que Muse traduce de lo que dice el manager."""
from vtshow.reloj import HORA, MINUTO

from conftest import cancion_en_fila, chat, en_vivo


def cmd(p, comando, clave=None, **args):
    cmd.n = getattr(cmd, "n", 0) + 1
    return p.app.comandos["pixela"].recibir(clave=clave or f"c{cmd.n}", comando=comando, args=args,
                                          texto_original=f"(prueba) {comando}")


def test_di_esto_se_encola_tal_cual_antes_que_el_chat(p, reloj):
    en_vivo(p, reloj)
    p.fila.encolar(tipo="linea", prioridad=5, origen="cerebro", clave="chat", texto="del chat")
    r = cmd(p, "decir", texto="sí perro, así me gusta")
    assert r["estado"] == "hecho"
    t = p.fila.tomar("c")
    assert t["texto"] == "sí perro, así me gusta" and t["origen"] == "manager"


def test_el_mismo_comando_dos_veces_no_duplica(p, reloj):
    en_vivo(p, reloj)
    a = cmd(p, "decir", clave="misma", texto="hola")
    b = cmd(p, "decir", clave="misma", texto="hola")
    assert a["id"] == b["id"]
    assert p.db.valor("SELECT COUNT(*) FROM tareas") == 1


def test_no_digas_eso_reemplaza_la_linea_pendiente(p, reloj):
    en_vivo(p, reloj)
    tid = p.fila.encolar(tipo="linea", prioridad=5, origen="cerebro", clave="x", texto="algo feo")
    r = cmd(p, "reemplazar_linea", texto="sí perro, así me gusta")
    assert r["resultado"]["tarea_id"] == tid
    assert p.fila.detalle(tid)["texto"] == "sí perro, así me gusta"


def test_no_digas_eso_con_la_linea_ya_sonando_sugiere_cortar(p, reloj):
    en_vivo(p, reloj)
    p.fila.encolar(tipo="linea", prioridad=5, origen="cerebro", clave="x", texto="algo feo")
    p.fila.tomar("c")
    r = cmd(p, "reemplazar_linea", texto="otra cosa")
    assert r["estado"] == "rechazado" and r["resultado"]["codigo"] == "linea_ya_sonando"
    r = cmd(p, "cortar_y_decir", texto="otra cosa")
    assert r["estado"] == "hecho"
    assert p.fila.tomar("c")["texto"] == "otra cosa"


def test_lo_de_alto_riesgo_espera_confirmacion(p, reloj):
    en_vivo(p, reloj)
    for comando, args in (("cortar_stream", {}), ("olvidar_persona", {"persona_id": 1}), ("autorizar_autonomia", {})):
        assert cmd(p, comando, **args)["estado"] == "esperando_confirmacion", comando


def test_vaciar_la_fila_es_de_riesgo_medio_y_se_ejecuta_sin_confirmar(p, reloj):
    en_vivo(p, reloj)
    p.fila.encolar(tipo="linea", prioridad=5, origen="cerebro", clave="x", texto="pendiente")
    r = cmd(p, "vaciar_fila")
    assert r["riesgo"] == "medio" and r["estado"] == "hecho"
    assert p.db.valor("SELECT estado FROM tareas") == "cancelada"


def test_callate_corta_lo_actual_y_vence_solo(p, reloj):
    en_vivo(p, reloj)
    p.fila.encolar(tipo="linea", prioridad=5, origen="cerebro", clave="x", texto="hablando")
    tomada = p.fila.tomar("c")
    cmd(p, "silenciar", minutos=10)
    assert p.fila.detalle(tomada["id"])["estado"] == "interrumpida"
    p.fila.encolar(tipo="linea", prioridad=2, origen="manager", clave="y", texto="después")
    assert p.fila.tomar("c") is None
    reloj.avanzar(11 * MINUTO)
    assert p.fila.tomar("c")["texto"] == "después"


def test_no_vuelvas_a_decir_eso_bloquea_propuestas_futuras(p, reloj):
    from vtshow.errores import Rechazado
    from vtshow.nucleo import cerebro
    import pytest
    en_vivo(p, reloj)
    cmd(p, "evitar", valor="pastel de chocolate")
    iid = chat(p, "ana", "hola")["interaccion_id"]
    with pytest.raises(Rechazado):
        cerebro.proponer(p, texto="Me encanta el pastel de chocolate", clave="x", atiende=[iid])


def test_al_despedirte_felicita_a_pepe(p, reloj, mundo):
    sid = en_vivo(p, reloj)
    cmd(p, "agregar_a_cierre", texto="¡Feliz cumpleaños, Pepe!", tipo="felicitar")
    p.app.programador.iniciar_cierre(p, sid)
    mundo.vaciar()
    dichos = [a.texto for a in mundo.voz.registro]
    assert "¡Feliz cumpleaños, Pepe!" in dichos
    assert dichos.index("¡Feliz cumpleaños, Pepe!") < next(i for i, d in enumerate(dichos) if "Gracias por venir" in d)
    assert p.db.valor("SELECT estado FROM pendientes_cierre") == "dicho"


def test_cancion_del_manager_pasa_antes_que_las_del_chat_en_la_cocina(p, reloj):
    en_vivo(p, reloj)
    chat(p, "ana", "!cancion La del chat de Alguien")
    cmd(p, "pedir_cancion", titulo="La de José José", cuando="ya")
    t = p.app.anfitrion.cocina_tomar("pc")
    titulo = p.db.valor("SELECT titulo FROM canciones WHERE id = ?", (t["cancion_ref"],))
    assert titulo == "La de José José"


def test_retrasa_el_stream_hasta_las_7_25(nucleo, p, reloj):
    from datetime import datetime, time
    tz = p.paquete.tz
    hoy = datetime.fromtimestamp(reloj.ahora() / 1000, tz).date()
    inicio = int(datetime.combine(hoy, time(23, 0), tz).timestamp() * 1000)
    turno = nucleo.anfitrion.programar_turno("pixela", inicio, inicio + HORA)
    r = cmd(p, "reprogramar_inicio", hora="23:25")
    assert r["estado"] == "hecho", r
    t = nucleo.anfitrion.turno(turno)
    assert t["inicio"] == inicio + 25 * MINUTO and t["fin"] == inicio + HORA
    assert r["resultado"]["escena_mientras"] == "ESPERA"


def test_por_que_no_habla_explica_la_causa(p, reloj):
    en_vivo(p, reloj)
    cmd(p, "pausar", que="fila", minutos=5, motivo="probando audio")
    razones = cmd(p, "por_que_no_habla")["resultado"]["razones"]
    assert any("pausa_fila" in r and "probando audio" in r for r in razones)


def test_autorizar_la_autonomia_es_de_alto_riesgo(p, reloj):
    r = cmd(p, "autorizar_autonomia", dias=7)
    assert r["estado"] == "esperando_confirmacion"
    assert not p.app.anfitrion.autorizacion_vigente("pixela", reloj.ahora(), reloj.ahora() + HORA)
    p.app.comandos["pixela"].confirmar(r["id"])
    assert p.app.anfitrion.autorizacion_vigente("pixela", reloj.ahora(), reloj.ahora() + HORA)
    assert cmd(p, "revocar_autonomia")["resultado"]["revocadas"] == 1


def test_olvidar_a_una_persona_borra_lo_que_se_sabe_de_ella(p, reloj):
    en_vivo(p, reloj)
    r = chat(p, "ana", "me gusta el ska")
    p.comunidad.agregar_tema(r["persona_id"], "ska", r["interaccion_id"])
    p.comunidad.poner_cumpleanos(r["persona_id"], 3, 3)
    c = cmd(p, "olvidar_persona", persona_id=r["persona_id"])
    p.app.comandos["pixela"].confirmar(c["id"])
    ficha = p.comunidad.persona(r["persona_id"])
    assert ficha["temas"] == [] and ficha["cumpleanos"] is None and ficha["nombre_publico"] == "persona olvidada"
    assert p.db.valor("SELECT texto FROM interacciones WHERE id = ?", (r["interaccion_id"],)) is None


def test_saltar_cancion_pendiente(p, reloj):
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj)
    cmd(p, "saltar_cancion")
    assert p.fila.detalle(tid)["estado"] == "cancelada"


def test_comando_desconocido(p, reloj):
    import pytest
    from vtshow.errores import Rechazado
    with pytest.raises(Rechazado):
        cmd(p, "bailar")
