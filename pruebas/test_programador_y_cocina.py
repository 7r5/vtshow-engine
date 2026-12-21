"""El Programador abre y cierra solo, con autorización; la cocina es una a la vez."""
from datetime import datetime

import pytest

from vtshow.errores import InvarianteRota
from vtshow.nucleo.anfitrion import COCINA_LEASE_MS
from vtshow.reloj import HORA, MINUTO, SEGUNDO

from conftest import chat, en_vivo


def turno_en(nucleo, reloj, minutos=12, duracion=HORA):
    inicio = reloj.ahora() + minutos * MINUTO
    return nucleo.anfitrion.programar_turno("pixela", inicio, inicio + duracion), inicio


def conductor_vivo(p):
    p.fila.tomar("pod")  # el pod sondea la fila: eso es su latido


def test_sin_autorizacion_no_abre_y_avisa(nucleo, p, reloj):
    tid, inicio = turno_en(nucleo, reloj)
    reloj.avanzar(3 * MINUTO)
    conductor_vivo(p)
    nucleo.programador.tick()
    assert p.fila.sesion_activa() is None
    assert nucleo.anfitrion.turno(tid)["estado"] == "programado"
    assert any("no tiene autorización" in a["mensaje"] for a in nucleo.anfitrion.salud.alarmas_abiertas())
    nucleo.programador.tick()
    assert len(nucleo.anfitrion.salud.alarmas_abiertas()) == 1, "la alarma no se duplica en cada tick"


def test_con_autorizacion_abre_sale_al_aire_cierra_y_termina(nucleo, p, reloj, mundo):
    nucleo.anfitrion.autorizar("pixela", desde=reloj.ahora(), hasta=reloj.ahora() + 3 * HORA)
    tid, inicio = turno_en(nucleo, reloj)
    reloj.avanzar(3 * MINUTO)
    conductor_vivo(p)
    nucleo.programador.tick()
    s = p.fila.sesion_activa()
    assert s["estado"] == "espera" and nucleo.anfitrion.turno(tid)["estado"] == "preflight"

    reloj.avanzar(inicio - reloj.ahora())
    nucleo.programador.tick()
    assert p.fila.sesion_activa()["estado"] == "en_vivo"
    assert p.db.valor("SELECT receta FROM tareas") == "apertura"
    mundo.vaciar()

    reloj.avanzar(HORA)
    nucleo.programador.tick()
    assert p.fila.sesion_activa()["estado"] == "cierre"
    mundo.vaciar()
    nucleo.programador.tick()
    assert p.sesion(s["id"])["estado"] == "terminada"
    assert nucleo.anfitrion.turno(tid)["estado"] == "terminado"
    assert p.db.valor("SELECT COUNT(*) FROM resumenes_sesion") == 1


def test_preflight_falla_si_el_pod_no_sondea(nucleo, p, reloj):
    nucleo.anfitrion.autorizar("pixela", desde=reloj.ahora(), hasta=reloj.ahora() + 3 * HORA)
    tid, _ = turno_en(nucleo, reloj)
    reloj.avanzar(3 * MINUTO)
    nucleo.programador.tick()
    assert nucleo.anfitrion.turno(tid)["estado"] == "fallido"
    assert p.db.valor("SELECT estado FROM sesiones") == "abortada"
    assert any("preflight" in a["mensaje"] for a in nucleo.anfitrion.salud.alarmas_abiertas())


def test_un_freno_olvidado_se_revoca_antes_del_stream(nucleo, p, reloj):
    """El stop.txt del mediodía ya no puede silenciar el stream de la noche."""
    p.db.ejecutar("INSERT INTO interruptores (nombre, autor, motivo, desde, caduca_en) VALUES "
                  "('silencio', 'manager', 'pruebas de audio', ?, ?)", (reloj.ahora(), reloj.ahora() + 20 * HORA))
    nucleo.anfitrion.autorizar("pixela", desde=reloj.ahora(), hasta=reloj.ahora() + 3 * HORA)
    turno_en(nucleo, reloj)
    reloj.avanzar(3 * MINUTO)
    conductor_vivo(p)
    nucleo.programador.tick()
    assert p.fila.interruptores_vigentes() == set()
    assert any("revoqué el freno" in a["mensaje"] for a in p.salud.alarmas_abiertas())


def test_los_turnos_salen_del_horario_del_personaje(nucleo, p, reloj):
    nucleo.programador.tick()
    tz = p.paquete.tz
    turnos = nucleo.anfitrion.turnos("pixela")
    dias = {datetime.fromtimestamp(t["inicio"] / 1000, tz).strftime("%A %H:%M") for t in turnos}
    assert dias == {"Tuesday 19:00", "Thursday 19:00", "Saturday 19:00"}
    nucleo.programador._ultima_generacion = -10**15
    nucleo.programador.tick()
    assert len(nucleo.anfitrion.turnos("pixela")) == len(turnos), "generar turnos es idempotente"


def test_dos_turnos_no_se_enciman_en_la_maquina(nucleo, reloj):
    turno_en(nucleo, reloj, minutos=60)
    with pytest.raises(InvarianteRota) as e:
        turno_en(nucleo, reloj, minutos=100)
    assert e.value.codigo == "turno_traslapado"


def test_cortar_el_stream_lleva_a_la_despedida(nucleo, p, reloj, mundo):
    en_vivo(p, reloj)
    r = nucleo.comandos["pixela"].recibir(clave="corte", comando="cortar_stream")
    nucleo.comandos["pixela"].confirmar(r["id"])
    assert p.fila.sesion_activa()["estado"] == "cierre"
    mundo.vaciar()
    assert any("Gracias por venir" in a.texto for a in mundo.voz.registro)


def test_corte_con_el_conductor_muerto_alarma_en_el_cierre(nucleo, p, reloj):
    """El corte también se vigila: si el Conductor muere a media despedida, su latido viejo
    alarma durante el cierre igual que en vivo (antes el cierre no se revisaba y la sesión
    se quedaba en silencio hasta el tope de 15 min)."""
    en_vivo(p, reloj)
    r = nucleo.comandos["pixela"].recibir(clave="corte", comando="cortar_stream")
    nucleo.comandos["pixela"].confirmar(r["id"])
    assert p.fila.sesion_activa()["estado"] == "cierre"
    conductor_vivo(p)                       # tomó la despedida… y no volvió a latir
    reloj.avanzar(61 * SEGUNDO)
    nucleo.programador.tick()
    assert any("conductor" in a["mensaje"] for a in p.salud.alarmas_abiertas())


def test_corte_que_no_termina_levanta_su_propia_alarma(nucleo, p, reloj):
    """Una despedida atascada (el Conductor vivo pero el cierre sin acabar) alarma con nombre
    propio al pasar CORTE_ALARMA_MS, sin esperar al tope de 15 min, y sin duplicarse."""
    from vtshow.nucleo.programador import CORTE_ALARMA_MS
    en_vivo(p, reloj)
    r = nucleo.comandos["pixela"].recibir(clave="corte", comando="cortar_stream")
    nucleo.comandos["pixela"].confirmar(r["id"])
    reloj.avanzar(CORTE_ALARMA_MS - SEGUNDO)
    nucleo.programador.tick()
    assert not any("no se ha terminado de ejecutar" in a["mensaje"] for a in p.salud.alarmas_abiertas())
    reloj.avanzar(2 * SEGUNDO)
    nucleo.programador.tick()
    nucleo.programador.tick()
    propias = [a for a in p.salud.alarmas_abiertas() if "no se ha terminado de ejecutar" in a["mensaje"]]
    assert len(propias) == 1 and propias[0]["severidad"] == "critica"


def test_el_corte_salta_las_canciones_de_cierre_y_va_a_la_despedida(nucleo, p, reloj):
    """Review del #112: un corte del manager no canta las canciones «al cierre» antes de
    despedirse (medido en la review: la despedida empezaba 495 s después del corte)."""
    from vtshow.nucleo import pedidos
    en_vivo(p, reloj)
    pid = pedidos.desde_manager(p, titulo="De cierre", artista="Alguien", url=None,
                                cuando="al_cierre", comando_id=None)
    cid = p.db.valor("SELECT cancion_id FROM pedidos_cancion WHERE id = ?", (pid,))
    pedidos.cancion_lista(p, cid, archivo_ref="canciones/x.mp3", sha256="a" * 64, duracion_ms=4 * MINUTO)
    r = nucleo.comandos["pixela"].recibir(clave="corte", comando="cortar_stream")
    nucleo.comandos["pixela"].confirmar(r["id"])
    assert p.fila.sesion_activa()["estado"] == "cierre"
    assert p.db.valor("SELECT COUNT(*) FROM tareas WHERE tipo = 'cancion'") == 0, \
        "el corte encoló la canción de cierre antes que la despedida"
    assert p.db.valor("SELECT COUNT(*) FROM tareas WHERE clave_idempotencia LIKE 'cierre-%'") == 1


def test_el_corte_interrumpe_lo_que_suena_y_suspende_la_autorizacion(nucleo, p, reloj):
    """Review del #112: el corte detiene la salida — interrumpe la tarea en curso y revoca la
    autorización de autonomía del turno (lo que el relé vigila para mandar a Twitch)."""
    from conftest import cancion_en_fila, pasar_gracia
    nucleo.anfitrion.autorizar("pixela", desde=reloj.ahora() - HORA, hasta=reloj.ahora() + 3 * HORA)
    en_vivo(p, reloj)
    cancion_en_fila(p, reloj)
    pasar_gracia(p, reloj)
    tomada = p.fila.tomar("pod")
    assert tomada is not None and p.fila.en_curso()["id"] == tomada["id"]
    r = nucleo.comandos["pixela"].recibir(clave="corte", comando="cortar_stream")
    nucleo.comandos["pixela"].confirmar(r["id"])
    assert p.db.valor("SELECT estado FROM tareas WHERE id = ?", (tomada["id"],)) == "interrumpida"
    assert not nucleo.anfitrion.autorizacion_vigente("pixela", reloj.ahora(), reloj.ahora() + HORA), \
        "la autorización del turno siguió vigente tras el corte: el relé seguiría mandando"


def test_el_corte_suspende_solo_el_turno_y_no_la_semana(nucleo, p, reloj):
    """Re-review del #112: `revocar(slug)` revocaba TODAS las autorizaciones vigentes
    (7 días por defecto): tras un corte, los turnos siguientes ya no abrían. El corte
    suspende solo el turno cortado: la autorización se parte alrededor del turno, el
    resto de la semana sigue vigente y la suspensión queda registrada como señal
    explícita de «cortada» (distinta de «sin autorización» o de un fallo de red)."""
    desde = reloj.ahora() - HORA
    hasta = reloj.ahora() + 7 * 24 * HORA
    nucleo.anfitrion.autorizar("pixela", desde=desde, hasta=hasta)
    en_vivo(p, reloj)   # turno: ahora .. ahora + 2 h
    r = nucleo.comandos["pixela"].recibir(clave="corte", comando="cortar_stream")
    nucleo.comandos["pixela"].confirmar(r["id"])
    assert not nucleo.anfitrion.autorizacion_vigente("pixela", reloj.ahora(), reloj.ahora() + HORA), \
        "el turno cortado siguió autorizado: el relé seguiría mandando"
    assert nucleo.anfitrion.suspension_actual("pixela") is not None, \
        "el corte no quedó registrado como suspensión explícita del turno"
    # La semana NO se apagó: un turno de mañana y uno de dentro de 3 días siguen autorizados.
    assert nucleo.anfitrion.autorizacion_vigente("pixela", reloj.ahora() + 26 * HORA, reloj.ahora() + 27 * HORA)
    assert nucleo.anfitrion.autorizacion_vigente("pixela", reloj.ahora() + 74 * HORA, reloj.ahora() + 75 * HORA)
    # Y revocar de verdad (el comando del manager) sigue apagándolo todo.
    assert nucleo.anfitrion.revocar("pixela") >= 1
    assert not nucleo.anfitrion.autorizacion_vigente("pixela", reloj.ahora() + 26 * HORA, reloj.ahora() + 27 * HORA)


def test_un_corte_cerca_del_fin_sigue_suspendido_tras_el_fin_programado(nucleo, p, reloj):
    """Re-review del #112: corte a 1 min del fin. Al pasar el fin programado la sesión
    sigue en «cierre» (hasta el tope de 15 min desde el corte), pero la suspensión y el
    hueco en la autorización acababan en `fin`: el tramo de después volvía a cubrir el
    instante, `suspension_actual` ya no veía nada y el relé no cortaba nunca. Ahora
    ambos duran hasta `max(fin, corte + CIERRE_MAXIMO_MS)`."""
    from vtshow.nucleo.anfitrion import CORTE_CIERRE_MAXIMO_MS
    from vtshow.nucleo.programador import CIERRE_MAXIMO_MS
    assert CORTE_CIERRE_MAXIMO_MS == CIERRE_MAXIMO_MS, \
        "la suspensión tiene que durar lo que el cierre puede durar tras un corte"
    nucleo.anfitrion.autorizar("pixela", desde=reloj.ahora() - HORA, hasta=reloj.ahora() + 7 * 24 * HORA)
    en_vivo(p, reloj)   # turno: ahora .. ahora + 2 h
    reloj.avanzar(2 * HORA - MINUTO)   # 1 min antes del fin programado
    r = nucleo.comandos["pixela"].recibir(clave="corte", comando="cortar_stream")
    nucleo.comandos["pixela"].confirmar(r["id"])
    assert p.fila.sesion_activa()["estado"] == "cierre"
    reloj.avanzar(2 * MINUTO)   # ya pasó el fin programado; la sesión sigue en cierre
    s = p.fila.sesion_activa()
    assert s is not None and s["estado"] == "cierre"
    assert nucleo.anfitrion.suspension_actual("pixela") is not None, \
        "la suspensión se perdió al pasar el fin programado: el relé no cortaría nunca"
    assert not nucleo.anfitrion.autorizacion_vigente("pixela", reloj.ahora(), reloj.ahora()), \
        "el hueco de la autorización se cerró al pasar el fin: volvió a cubrir el instante"
    estado = nucleo.anfitrion.estado_autonomia("pixela")
    assert estado["cortada"] is True and estado["vigente"] is False
    # La suspensión de ESTE turno se sigue encontrando por el turno (es la fuente de los topes).
    assert nucleo.anfitrion.suspension_de_turno(
        "pixela", s["inicio_programado"], s["fin_programado"]) is not None
    # Y no dura para siempre: pasado el tope desde el corte, ya no hay suspensión vigente.
    reloj.avanzar(CIERRE_MAXIMO_MS)
    assert nucleo.anfitrion.suspension_actual("pixela") is None


def test_estado_autonomia_distingue_cortada_de_sin_autorizacion(nucleo, p, reloj):
    """Re-review del #112 (la señal para /autonomia de #103): el estado que el relé
    consulta expone `cortada` —la suspensión vigente— aparte de `vigente`: «sin
    autorización» no es lo mismo que «cortada», y con autorización sin corte tampoco."""
    sin = nucleo.anfitrion.estado_autonomia("pixela")
    assert sin == {"vigente": False, "hasta": None, "cortada": False}
    hasta = reloj.ahora() + 7 * 24 * HORA
    nucleo.anfitrion.autorizar("pixela", desde=reloj.ahora() - HORA, hasta=hasta)
    con = nucleo.anfitrion.estado_autonomia("pixela")
    assert con["vigente"] is True and con["hasta"] == hasta and con["cortada"] is False
    en_vivo(p, reloj)
    r = nucleo.comandos["pixela"].recibir(clave="corte", comando="cortar_stream")
    nucleo.comandos["pixela"].confirmar(r["id"])
    cortada = nucleo.anfitrion.estado_autonomia("pixela")
    assert cortada["cortada"] is True and cortada["vigente"] is False


def test_el_tope_del_corte_se_lee_de_la_base_tras_un_reinicio(nucleo, p, reloj):
    """Re-review del #112: el instante del corte vivía solo en memoria (`_cortes`): si el
    Núcleo se reiniciaba a media despedida, el tope de 15 min volvía a contar desde el fin
    programado. Ahora se toma del `creada_en` de la suspensión del turno en la base: un
    Programador nuevo (memoria vacía) termina la sesión a los 15 min DEL CORTE."""
    from vtshow.nucleo.programador import CIERRE_MAXIMO_MS, Programador
    en_vivo(p, reloj)   # fin programado: ahora + 2 h
    r = nucleo.comandos["pixela"].recibir(clave="corte", comando="cortar_stream")
    nucleo.comandos["pixela"].confirmar(r["id"])
    nucleo.programador = Programador(nucleo)   # «reinicio»: la memoria de cortes nace vacía
    assert nucleo.programador._cortes == {}
    reloj.avanzar(CIERRE_MAXIMO_MS + SEGUNDO)
    nucleo.programador.tick()
    assert p.fila.sesion_activa() is None, \
        "tras el reinicio el tope volvió a contar desde el fin programado, no desde el corte"
    assert p.sesion(p.db.valor("SELECT MAX(id) FROM sesiones"))["estado"] == "terminada"


def test_el_tope_del_corte_cuenta_desde_el_corte_no_desde_el_fin(nucleo, p, reloj):
    """Review del #112: corte a los 10 min de un show de 2 h con la despedida atorada: la
    sesión se termina a los 15 min DEL CORTE, no 15 min después del fin programado."""
    from vtshow.nucleo.programador import CIERRE_MAXIMO_MS
    en_vivo(p, reloj)   # fin programado: ahora + 2 h
    r = nucleo.comandos["pixela"].recibir(clave="corte", comando="cortar_stream")
    nucleo.comandos["pixela"].confirmar(r["id"])
    reloj.avanzar(CIERRE_MAXIMO_MS + SEGUNDO)
    nucleo.programador.tick()
    assert p.fila.sesion_activa() is None
    assert p.sesion(p.db.valor("SELECT MAX(id) FROM sesiones"))["estado"] == "terminada"


def test_un_cierre_normal_no_levanta_la_alarma_de_corte_antes_de_la_despedida(nucleo, p, reloj):
    """Review del #112: en un cierre programado, los minutos de canciones de cierre previos a
    la despedida no son un corte atorado: la alarma no se levanta antes de que la tarea de
    despedida se tome."""
    from vtshow.nucleo.programador import CORTE_ALARMA_MS
    sid = en_vivo(p, reloj)
    nucleo.programador.iniciar_cierre(p, sid)
    reloj.avanzar(CORTE_ALARMA_MS + MINUTO)
    nucleo.programador.tick()
    assert not any("no se ha terminado de ejecutar" in a["mensaje"] for a in p.salud.alarmas_abiertas())


def test_terminar_la_sesion_resuelve_la_alarma_del_corte(nucleo, p, reloj):
    """Review del #112 (mutación cazada): quitar la resolución de la alarma en
    `terminar_sesion` tiene que romper esta prueba — también cuando se termina por el tope."""
    sid = en_vivo(p, reloj)
    p.salud.alarma("programador", "critica", "el corte no terminó", clave=f"corte-sin-terminar-{sid}")
    nucleo.programador.terminar_sesion(p, sid, "fin del turno")
    assert not any(a["mensaje"] == "el corte no terminó" for a in p.salud.alarmas_abiertas())


# ── cocina ────────────────────────────────────────────────────────

def test_dos_cocineros_y_solo_uno_cocina(nucleo, p, reloj):
    en_vivo(p, reloj)
    chat(p, "ana", "!cancion Cielito lindo de Alguien")
    chat(p, "beto", "!cancion Bésame mucho de Alguien")
    a = nucleo.anfitrion.cocina_tomar("pc-1")
    b = nucleo.anfitrion.cocina_tomar("pc-2")
    assert a is not None and b is None
    with pytest.raises(InvarianteRota) as e:
        nucleo.anfitrion.db.ejecutar("UPDATE trabajos_cocina SET estado = 'cocinando', lease_dueno = 'pc-2', "
                                     "lease_hasta = 1 WHERE estado = 'pendiente'")
    assert e.value.codigo == "una_cocina_viva"


def test_cocina_que_deja_de_latir_queda_atorada_y_no_se_reintenta_sola(nucleo, p, reloj):
    """Lección del 2026-12-15: el proceso puede seguir vivo en la PC. Nadie más cocina; decide el manager."""
    en_vivo(p, reloj)
    chat(p, "ana", "!cancion Cielito lindo de Alguien")
    chat(p, "beto", "!cancion Bésame mucho de Alguien")
    a = nucleo.anfitrion
    t = a.cocina_tomar("pc-1")
    reloj.avanzar(COCINA_LEASE_MS + SEGUNDO)
    a.cocina_recuperar()
    assert a.trabajo(t["id"])["estado"] == "atorada"
    reloj.avanzar(60 * MINUTO)
    a.cocina_recuperar()
    assert a.cocina_tomar("pc-2") is None, "una atorada bloquea: nunca dos cocinas, nunca un timeout silencioso"
    assert any(x["severidad"] == "critica" and "destrabe" in x["mensaje"]
               for x in a.salud.alarmas_abiertas())
    with pytest.raises(InvarianteRota) as e:
        a.db.ejecutar("UPDATE trabajos_cocina SET estado = 'cocinando', lease_dueno = 'pc-2', lease_hasta = 1 "
                      "WHERE estado = 'pendiente'")
    assert e.value.codigo == "una_cocina_viva"


def test_si_la_cocina_atorada_vuelve_a_latir_sigue_y_entrega(nucleo, p, reloj):
    en_vivo(p, reloj)
    chat(p, "ana", "!cancion Cielito lindo de Alguien")
    a = nucleo.anfitrion
    t = a.cocina_tomar("pc-1")
    reloj.avanzar(COCINA_LEASE_MS + SEGUNDO)
    a.cocina_recuperar()
    assert a.cocina_latido(t["id"], "pc-1")["continuar"] is True
    assert a.trabajo(t["id"])["estado"] == "cocinando"
    assert a.cocina_latido(t["id"], "pc-2")["continuar"] is False, "otro trabajador no se la apropia"
    nucleo.cocina_resultado(t["id"], "pc-1", ok=True, archivo_ref="c.mp3", sha256="b" * 64, duracion_ms=3 * MINUTO)
    assert a.trabajo(t["id"])["estado"] == "lista"
    assert not [x for x in a.salud.alarmas_abiertas() if x["severidad"] == "critica"]


@pytest.mark.parametrize("accion, estado", [("reintentar", "pendiente"), ("descartar", "fallida")])
def test_el_manager_destraba_la_cocina(nucleo, p, reloj, accion, estado):
    en_vivo(p, reloj)
    chat(p, "ana", "!cancion Cielito lindo de Alguien")
    a = nucleo.anfitrion
    t = a.cocina_tomar("pc-1")
    reloj.avanzar(COCINA_LEASE_MS + SEGUNDO)
    a.cocina_recuperar()
    r = nucleo.comandos["pixela"].recibir(clave="d1", comando="destrabar_cocina", args={"accion": accion})
    assert r["estado"] == "hecho" and r["riesgo"] == "medio"
    assert a.trabajo(t["id"])["estado"] == estado
    if accion == "reintentar":
        assert a.cocina_tomar("pc-2")["id"] == t["id"]
    else:
        assert p.db.valor("SELECT estado FROM canciones WHERE id = ?", (t["cancion_ref"],)) == "fallida"


def test_cancion_lista_entra_a_la_fila_y_se_canta(nucleo, p, reloj, mundo):
    en_vivo(p, reloj)
    chat(p, "ana", "!cancion Amor eterno de Rocío Dúrcal")
    acuse = p.db.valor("SELECT texto FROM tareas WHERE tipo = 'linea'")
    assert "ana" in acuse and "Amor eterno" in acuse
    t = nucleo.anfitrion.cocina_tomar("pc")
    nucleo.cocina_resultado(t["id"], "pc", ok=True, archivo_ref="canciones/x.mp3", sha256="b" * 64,
                            duracion_ms=3 * MINUTO, bpm=92.0)
    mundo.vaciar()
    assert p.db.valor("SELECT estado FROM pedidos_cancion") == "cantada"
    assert p.db.valor("SELECT bpm FROM canciones") == 92.0


def test_si_no_la_encuentra_pide_el_link_y_lo_espera(nucleo, p, reloj, mundo):
    en_vivo(p, reloj)
    chat(p, "ana", "!cancion Rarísima de Nadie")
    t = nucleo.anfitrion.cocina_tomar("pc")
    nucleo.cocina_resultado(t["id"], "pc", ok=False, no_encontrada=True)
    assert p.db.valor("SELECT estado FROM pedidos_cancion") == "espera_link"
    assert any("pásame el link" in (x["texto"] or "") for x in p.db.todos("SELECT texto FROM tareas"))
    chat(p, "ana", "aquí está https://youtu.be/abc")
    assert p.db.valor("SELECT fuente_url FROM canciones") == "https://youtu.be/abc"
    assert nucleo.anfitrion.cocina_tomar("pc") is not None


def test_resultado_sin_archivo_no_cuenta_como_lista(nucleo, p, reloj):
    en_vivo(p, reloj)
    chat(p, "ana", "!cancion Cielito lindo de Alguien")
    t = nucleo.anfitrion.cocina_tomar("pc")
    with pytest.raises(InvarianteRota):
        nucleo.cocina_resultado(t["id"], "pc", ok=True, archivo_ref=None, sha256=None, duracion_ms=None)
    assert p.db.valor("SELECT estado FROM canciones") == "en_cocina"
