"""El Programador abre y cierra solo, con autorización; la cocina es una a la vez."""
from datetime import datetime

import pytest

from vtshow.errores import InvarianteRota, Rechazado
from vtshow.nucleo.anfitrion import COCINA_LEASE_MS
from vtshow.reloj import HORA, MINUTO, SEGUNDO

from conftest import chat, en_vivo


def turno_en(nucleo, reloj, minutos=12, duracion=HORA):
    inicio = reloj.ahora() + minutos * MINUTO
    return nucleo.anfitrion.programar_turno("pixela", inicio, inicio + duracion), inicio


POD_SANO = {"pagina_ms": 120, "escena": "YA COMENZAMOS", "audio_db": -18.0, "mediamtx": True, "ffmpeg": True}


def pod_sano(p, **cambios):
    p.salud.reportar_pod({**POD_SANO, **cambios})  # el reporte del pod de mentira (#28)


def conductor_vivo(p):
    p.fila.tomar("pod")  # el pod sondea la fila: eso es su latido
    pod_sano(p)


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
    tid, inicio = turno_en(nucleo, reloj)
    reloj.avanzar(3 * MINUTO)
    nucleo.programador.tick()
    # Una falla no aborta a la primera: se reevalúa hasta la hora de inicio.
    assert nucleo.anfitrion.turno(tid)["estado"] == "preflight"
    reloj.avanzar(inicio - reloj.ahora())
    nucleo.programador.tick()
    assert nucleo.anfitrion.turno(tid)["estado"] == "fallido"
    assert p.db.valor("SELECT estado FROM sesiones") == "abortada"
    assert any("preflight" in a["mensaje"] for a in nucleo.anfitrion.salud.alarmas_abiertas())


def _preflight_con_pod(nucleo, p, reloj, reporte):
    """Un turno autorizado con el Conductor vivo y el pod reportando `reporte` (None = no reporta).

    Si el preflight no pasa a la primera, el reloj avanza hasta la hora de inicio con el
    pod reportando lo mismo (fresco) y el Conductor sondeando: la reevaluación de cada
    tick es lo que se prueba, y el aborto llega a la hora de inicio, no antes.
    """
    nucleo.anfitrion.autorizar("pixela", desde=reloj.ahora(), hasta=reloj.ahora() + 3 * HORA)
    tid, inicio = turno_en(nucleo, reloj)
    reloj.avanzar(3 * MINUTO)
    p.fila.tomar("pod")
    if reporte is not None:
        p.salud.reportar_pod(reporte)
    nucleo.programador.tick()
    # La sesión, no el turno: el turno sigue en «preflight» también cuando la sesión ya
    # pasó a «espera» (solo cambia al salir al aire), y avanzar ahí la pondría en vivo.
    sesion = p.fila.sesion_activa()
    if sesion is not None and sesion["estado"] == "preflight":
        reloj.avanzar(inicio - reloj.ahora())
        p.fila.tomar("pod")
        if reporte is not None:
            p.salud.reportar_pod(reporte)
        nucleo.programador.tick()
    return tid


def _abortada_con(nucleo, p, tid, *trozos):
    assert nucleo.anfitrion.turno(tid)["estado"] == "fallido"
    assert p.db.valor("SELECT estado FROM sesiones") == "abortada"
    motivo = p.db.valor("SELECT motivo_fin FROM sesiones")
    for t in trozos:
        assert t in motivo, f"falta «{t}» en el motivo: {motivo}"
    assert any(a["severidad"] == "critica" and "preflight" in a["mensaje"]
               for a in nucleo.anfitrion.salud.alarmas_abiertas())


def test_preflight_falla_si_el_pod_no_reporta(nucleo, p, reloj):
    """Un pod caído no reporta nada: el turno no abre (#28)."""
    tid = _preflight_con_pod(nucleo, p, reloj, None)
    _abortada_con(nucleo, p, tid, "no reportó su estado")


def test_preflight_falla_con_el_reporte_del_pod_vencido(nucleo, p, reloj):
    pod_sano(p)
    reloj.avanzar(3 * MINUTO)  # el reporte quedó viejo; el Conductor sí sigue sondeando
    tid = _preflight_con_pod(nucleo, p, reloj, None)
    _abortada_con(nucleo, p, tid, "no reportó su estado")


def test_preflight_falla_si_la_pagina_esta_muda(nucleo, p, reloj):
    tid = _preflight_con_pod(nucleo, p, reloj, {**POD_SANO, "pagina_ms": 4500})
    _abortada_con(nucleo, p, tid, "página", "muda")


def test_preflight_falla_si_la_pagina_no_reporta(nucleo, p, reloj):
    tid = _preflight_con_pod(nucleo, p, reloj, {**POD_SANO, "pagina_ms": None})
    _abortada_con(nucleo, p, tid, "página del pod no reporta")


def test_preflight_falla_con_la_escena_equivocada(nucleo, p, reloj):
    tid = _preflight_con_pod(nucleo, p, reloj, {**POD_SANO, "escena": "EN VIVO"})
    _abortada_con(nucleo, p, tid, "escena", "EN VIVO", "YA COMENZAMOS")


def test_preflight_falla_si_el_stream_va_en_silencio(nucleo, p, reloj):
    tid = _preflight_con_pod(nucleo, p, reloj, {**POD_SANO, "audio_db": -120.0})
    _abortada_con(nucleo, p, tid, "silencio")


def test_preflight_falla_si_el_pod_no_midio_el_audio(nucleo, p, reloj):
    tid = _preflight_con_pod(nucleo, p, reloj, {**POD_SANO, "audio_db": None})
    _abortada_con(nucleo, p, tid, "no midió el audio")


def test_preflight_falla_sin_mediamtx_o_sin_ffmpeg(nucleo, p, reloj):
    tid = _preflight_con_pod(nucleo, p, reloj, {**POD_SANO, "mediamtx": False, "ffmpeg": False})
    _abortada_con(nucleo, p, tid, "MediaMTX", "FFmpeg")


def test_preflight_pasa_con_el_pod_sano(nucleo, p, reloj):
    tid = _preflight_con_pod(nucleo, p, reloj, dict(POD_SANO))
    assert p.fila.sesion_activa()["estado"] == "espera"
    assert nucleo.anfitrion.turno(tid)["estado"] == "preflight"


def test_una_falla_momentanea_no_tumba_el_stream_si_se_cura_antes_del_inicio(nucleo, p, reloj):
    """El preflight reevalúa hasta la hora de inicio: un silencio de una muestra no aborta."""
    nucleo.anfitrion.autorizar("pixela", desde=reloj.ahora(), hasta=reloj.ahora() + 3 * HORA)
    tid, inicio = turno_en(nucleo, reloj)
    reloj.avanzar(3 * MINUTO)
    conductor_vivo(p)
    pod_sano(p, audio_db=-120.0)  # una muestra en silencio (entre canciones, p. ej.)
    nucleo.programador.tick()
    assert nucleo.anfitrion.turno(tid)["estado"] == "preflight", "abortó a la primera falla"
    assert not [a for a in nucleo.anfitrion.salud.alarmas_abiertas() if a["severidad"] == "critica"]
    pod_sano(p)  # el siguiente reporte ya trae audio
    reloj.avanzar(2 * MINUTO)
    nucleo.programador.tick()
    assert p.fila.sesion_activa()["estado"] == "espera"


def test_un_chequeo_que_truena_cuenta_como_motivo_y_no_traba_la_sesion(nucleo, p, reloj):
    """Un chequeo que lanza no rompe el tick ni deja la sesión en preflight sin alarma."""
    def chequeo_roto(p_):
        raise TypeError("dato raro")

    nucleo.programador.chequeos = [chequeo_roto, *nucleo.programador.chequeos]
    tid = _preflight_con_pod(nucleo, p, reloj, dict(POD_SANO))
    _abortada_con(nucleo, p, tid, "chequeo_roto", "no se pudo correr")


def test_un_reporte_mal_formado_no_llega_a_la_base(p):
    with pytest.raises(ValueError):
        p.salud.reportar_pod({**POD_SANO, "audio_db": "fuerte"})
    assert p.salud.reporte_pod() == (None, None)


def test_el_audio_no_se_chequea_si_la_escena_inicial_es_silenciosa(nucleo, p, reloj, monkeypatch):
    from vtshow.nucleo import programador
    monkeypatch.setattr(programador, "_inicial_tiene_musica", lambda p_: False)
    tid = _preflight_con_pod(nucleo, p, reloj, {**POD_SANO, "audio_db": -120.0})
    assert p.fila.sesion_activa()["estado"] == "espera"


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


def test_un_freno_puesto_durante_el_preflight_no_se_revoca(nucleo, p, reloj):
    """El freno que el manager pone DURANTE el preflight es una orden para este stream:
    la reevaluación de cada tick no lo revoca, ni cuando el pod se cura (review #105)."""
    nucleo.anfitrion.autorizar("pixela", desde=reloj.ahora(), hasta=reloj.ahora() + 3 * HORA)
    turno_en(nucleo, reloj)
    reloj.avanzar(3 * MINUTO)
    conductor_vivo(p)
    pod_sano(p, audio_db=-120.0)  # el preflight falla: el pod reporta silencio
    nucleo.programador.tick()
    assert p.fila.sesion_activa()["estado"] == "preflight"
    # El manager ve que el pod falla y pone el freno, ya con la sesión abierta.
    p.db.ejecutar("INSERT INTO interruptores (nombre, autor, motivo, desde, caduca_en) VALUES "
                  "('silencio', 'manager', 'el pod se oye mal', ?, ?)", (reloj.ahora(), reloj.ahora() + 20 * HORA))
    nucleo.programador.tick()
    assert p.fila.interruptores_vigentes() == {"silencio"}, "la reevaluación revocó el freno del manager"
    conductor_vivo(p)  # el pod se cura y el Conductor sigue sondeando
    reloj.avanzar(MINUTO)
    nucleo.programador.tick()
    assert p.fila.sesion_activa()["estado"] == "espera"
    assert p.fila.interruptores_vigentes() == {"silencio"}, "el stream quedó en espera sin el freno puesto"
    assert p.db.valor("SELECT revocado_en FROM interruptores") is None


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
    assert cortada["cortada"] is True and cortada["vigente"] is False, \
        "con el corte justo en el inicio del turno, vigente y cortada salían True a la vez"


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
# ── reprogramar_inicio: el modo lo ejecuta el Programador (#27) ──

def _iso(p, ms):
    return datetime.fromtimestamp(ms / 1000, p.paquete.tz).isoformat()


def _reprogramar(nucleo, p, clave, nuevo_inicio, modo):
    r = nucleo.comandos["pixela"].recibir(clave=clave, comando="reprogramar_inicio",
                                          args={"hora": _iso(p, nuevo_inicio), "modo": modo})
    assert r["estado"] == "hecho", r
    return r["resultado"]


def _turno_reprogramable(nucleo, reloj, minutos=30):
    """Autorización amplia y un turno que empieza en `minutos`: regresa (turno_id, inicio)."""
    nucleo.anfitrion.autorizar("pixela", desde=reloj.ahora() - HORA, hasta=reloj.ahora() + 6 * HORA)
    return turno_en(nucleo, reloj, minutos=minutos)


def _tick_con_conductor(nucleo, p):
    conductor_vivo(p)
    nucleo.programador.tick()


def test_al_aire_en_espera_sale_a_la_hora_de_siempre_y_abre_a_la_nueva(nucleo, p, reloj, mundo):
    tid, inicio = _turno_reprogramable(nucleo, reloj)
    nuevo = inicio + 25 * MINUTO
    r = _reprogramar(nucleo, p, "rep-1", nuevo, "al_aire_en_espera")
    assert r["modo"] == "al_aire_en_espera" and r["aire_desde"] == inicio
    t = nucleo.anfitrion.turno(tid)
    assert t["inicio"] == nuevo and t["modo_inicio"] == "al_aire_en_espera" and t["aire_desde"] == inicio

    # El preflight corre contra la hora de siempre (inicio - 10 min), no contra la nueva.
    reloj.avanzar(inicio - 10 * MINUTO - reloj.ahora())
    _tick_con_conductor(nucleo, p)
    s = p.fila.sesion_activa()
    assert s is not None and s["estado"] == "espera" and s["modo_inicio"] == "al_aire_en_espera"

    # A la hora de siempre: al aire, pero en la escena de espera y sin apertura.
    reloj.avanzar(inicio - reloj.ahora())
    _tick_con_conductor(nucleo, p)
    s = p.fila.sesion_activa()
    assert s["estado"] == "en_vivo" and s["espera_al_aire_en"] == inicio
    assert p.db.uno("SELECT 1 FROM tareas WHERE clave_idempotencia = ?", (f"espera-{s['id']}",))
    assert p.db.uno("SELECT 1 FROM tareas WHERE clave_idempotencia = ?", (f"apertura-{s['id']}",)) is None
    mundo.vaciar()
    assert mundo.escena.actual() == p.paquete.escenas["ESPERA"]

    # A la hora nueva: la apertura pone EN VIVO.
    reloj.avanzar(nuevo - reloj.ahora())
    _tick_con_conductor(nucleo, p)
    assert p.db.uno("SELECT 1 FROM tareas WHERE clave_idempotencia = ?", (f"apertura-{s['id']}",))
    mundo.vaciar()
    assert mundo.escena.actual() == p.paquete.escenas["EN_VIVO"]


def test_abrir_tarde_no_abre_hasta_la_hora_nueva(nucleo, p, reloj, mundo):
    tid, inicio = _turno_reprogramable(nucleo, reloj)
    nuevo = inicio + 25 * MINUTO
    r = _reprogramar(nucleo, p, "rep-2", nuevo, "abrir_tarde")
    assert r["aire_desde"] is None and r["escena_mientras"] is None
    t = nucleo.anfitrion.turno(tid)
    assert t["modo_inicio"] == "abrir_tarde" and t["aire_desde"] is None

    # Pasó la hora de siempre y no hay nada al aire: ni sesión en vivo ni tarea de espera.
    reloj.avanzar(inicio + MINUTO - reloj.ahora())
    _tick_con_conductor(nucleo, p)
    s = p.fila.sesion_activa()
    assert s is None or s["estado"] == "espera"
    assert p.db.valor("SELECT COUNT(*) FROM tareas WHERE clave_idempotencia LIKE 'espera-%'") == 0

    reloj.avanzar(nuevo - reloj.ahora())
    _tick_con_conductor(nucleo, p)
    s = p.fila.sesion_activa()
    assert s["estado"] == "en_vivo" and s["espera_al_aire_en"] is None
    assert p.db.uno("SELECT 1 FROM tareas WHERE clave_idempotencia = ?", (f"apertura-{s['id']}",))


def test_reprogramar_con_la_sesion_ya_abierta(nucleo, p, reloj, mundo):
    """El comando llega con la sesión en «espera» (preflight ya corrido): el modo
    se le aplica a esa sesión, no solo al turno."""
    tid, inicio = _turno_reprogramable(nucleo, reloj)
    reloj.avanzar(inicio - 9 * MINUTO - reloj.ahora())
    _tick_con_conductor(nucleo, p)
    s = p.fila.sesion_activa()
    assert s is not None and s["estado"] == "espera"

    nuevo = inicio + 20 * MINUTO
    _reprogramar(nucleo, p, "rep-3", nuevo, "al_aire_en_espera")
    s = p.fila.sesion_activa()
    assert s["inicio_programado"] == nuevo and s["modo_inicio"] == "al_aire_en_espera" \
        and s["aire_desde"] == inicio

    reloj.avanzar(inicio - reloj.ahora())
    _tick_con_conductor(nucleo, p)
    s = p.fila.sesion_activa()
    assert s["estado"] == "en_vivo" and s["espera_al_aire_en"] == inicio
    mundo.vaciar()
    assert mundo.escena.actual() == p.paquete.escenas["ESPERA"]

    reloj.avanzar(nuevo - reloj.ahora())
    _tick_con_conductor(nucleo, p)
    mundo.vaciar()
    assert mundo.escena.actual() == p.paquete.escenas["EN_VIVO"]


def test_en_la_fase_de_espera_al_aire_se_puede_mover_otra_vez(nucleo, p, reloj):
    tid, inicio = _turno_reprogramable(nucleo, reloj)
    nuevo = inicio + 25 * MINUTO
    _reprogramar(nucleo, p, "rep-4", nuevo, "al_aire_en_espera")
    reloj.avanzar(inicio - reloj.ahora())
    _tick_con_conductor(nucleo, p)
    assert p.fila.sesion_activa()["espera_al_aire_en"] == inicio

    # Todavía no abrió de verdad: mover la apertura otra vez es válido y el
    # aire_desde se queda en la hora que el público esperaba desde el principio.
    mas_tarde = nuevo + 15 * MINUTO
    r = nucleo.programador.reprogramar("pixela", mas_tarde, modo="al_aire_en_espera", fin="mantener")
    assert r["aire_desde"] == inicio
    assert p.fila.sesion_activa()["inicio_programado"] == mas_tarde

    # Pero ya al aire en espera no se puede «volver a cerrado».
    with pytest.raises(Rechazado) as e:
        nucleo.programador.reprogramar("pixela", mas_tarde + 15 * MINUTO, modo="abrir_tarde", fin="mantener")
    assert e.value.codigo == "ya_al_aire_en_espera"

    # Y una sesión que ya abrió de verdad no se mueve (como siempre).
    reloj.avanzar(mas_tarde - reloj.ahora())
    _tick_con_conductor(nucleo, p)
    assert p.db.uno("SELECT 1 FROM tareas WHERE clave_idempotencia LIKE 'apertura-%'")
    with pytest.raises(Rechazado) as e:
        nucleo.programador.reprogramar("pixela", mas_tarde + 30 * MINUTO,
                                       modo="al_aire_en_espera", fin="mantener")
    assert e.value.codigo == "ya_en_vivo"


def test_adelantar_con_al_aire_en_espera_abre_a_la_hora_nueva_no_a_la_vieja(nucleo, p, reloj, mundo):
    """Review de #104 (alta): adelantar el inicio con el modo por defecto no
    puede guardar `aire_desde` con la hora vieja, más tarde que la pedida."""
    tid, inicio = _turno_reprogramable(nucleo, reloj)
    nuevo = inicio - 10 * MINUTO
    r = _reprogramar(nucleo, p, "rep-adelanta", nuevo, "al_aire_en_espera")
    assert r["aire_desde"] is None
    t = nucleo.anfitrion.turno(tid)
    assert t["aire_desde"] is None and t["inicio_original"] == inicio

    reloj.avanzar(nuevo - reloj.ahora())
    _tick_con_conductor(nucleo, p)
    s = p.fila.sesion_activa()
    assert s["estado"] == "en_vivo" and s["espera_al_aire_en"] is None and s["abierta_en"] == nuevo
    assert p.db.uno("SELECT 1 FROM tareas WHERE clave_idempotencia = ?", (f"apertura-{s['id']}",))


def test_abrir_tarde_y_luego_al_aire_conserva_el_inicio_original(nucleo, p, reloj):
    """Review de #104 (baja): el `aire_desde` es la hora que el público
    esperaba al principio, no la primera hora movida con «abrir_tarde»."""
    tid, inicio = _turno_reprogramable(nucleo, reloj)
    _reprogramar(nucleo, p, "rep-orig-1", inicio + 25 * MINUTO, "abrir_tarde")
    r = _reprogramar(nucleo, p, "rep-orig-2", inicio + 40 * MINUTO, "al_aire_en_espera")
    assert r["aire_desde"] == inicio
    assert nucleo.anfitrion.turno(tid)["inicio_original"] == inicio


def test_autorizacion_solo_de_la_ventana_nueva_no_alcanza_para_salir_en_espera(nucleo, p, reloj):
    """Review de #104 (media): la autorización se revisa contra
    COALESCE(aire_desde, inicio), porque se sale al aire en `aire_desde`."""
    tid, inicio = _turno_reprogramable(nucleo, reloj)
    reloj.avanzar(inicio - 9 * MINUTO - reloj.ahora())
    _tick_con_conductor(nucleo, p)
    assert p.fila.sesion_activa()["estado"] == "espera"
    nuevo = inicio + 25 * MINUTO
    fin = inicio + HORA
    nucleo.anfitrion.revocar("pixela")
    nucleo.anfitrion.autorizar("pixela", desde=nuevo, hasta=fin)   # cubre la ventana nueva, no `inicio`
    with pytest.raises(Rechazado) as e:
        nucleo.programador.reprogramar("pixela", nuevo, modo="al_aire_en_espera", fin="mantener")
    assert e.value.codigo == "sin_autorizacion"


def test_sin_autorizacion_para_aire_desde_no_sale_en_espera_pero_abre_a_la_nueva(nucleo, p, reloj):
    """Review de #104 (media): antes de salir en espera se vuelve a revisar
    la autorización contra `aire_desde`."""
    tid, inicio = _turno_reprogramable(nucleo, reloj)
    nuevo = inicio + 25 * MINUTO
    _reprogramar(nucleo, p, "rep-sin-aire", nuevo, "al_aire_en_espera")
    fin = inicio + HORA
    nucleo.anfitrion.revocar("pixela")
    nucleo.anfitrion.autorizar("pixela", desde=nuevo, hasta=fin)
    reloj.avanzar(inicio - reloj.ahora())
    _tick_con_conductor(nucleo, p)
    s = p.fila.sesion_activa()
    assert s["estado"] == "espera" and s["espera_al_aire_en"] is None
    assert p.db.valor("SELECT COUNT(*) FROM tareas WHERE clave_idempotencia LIKE 'espera-%'") == 0
    assert any("no cubre la salida al aire en espera" in a["mensaje"]
               for a in nucleo.anfitrion.salud.alarmas_abiertas())
    reloj.avanzar(nuevo - reloj.ahora())
    _tick_con_conductor(nucleo, p)
    assert p.fila.sesion_activa()["estado"] == "en_vivo"


def test_durante_la_espera_al_aire_la_fila_solo_sirve_la_escena_de_espera(nucleo, p, reloj, mundo):
    """Review de #104 (media): mientras espera la apertura, el trabajo del
    show no corre: un saludo/línea encolada no la toma el Conductor."""
    tid, inicio = _turno_reprogramable(nucleo, reloj)
    nuevo = inicio + 25 * MINUTO
    _reprogramar(nucleo, p, "rep-espera-fila", nuevo, "al_aire_en_espera")
    reloj.avanzar(inicio - reloj.ahora())
    _tick_con_conductor(nucleo, p)
    s = p.fila.sesion_activa()
    assert s["espera_al_aire_en"] == inicio and s["abierta_en"] is None
    p.fila.encolar(tipo="linea", prioridad=1, origen="sistema", clave="linea-en-espera",
                   texto="esto no debe sonar todavía", sesion_id=s["id"])
    mundo.vaciar()
    assert mundo.escena.actual() == p.paquete.escenas["ESPERA"]
    linea = p.db.uno("SELECT estado FROM tareas WHERE clave_idempotencia = 'linea-en-espera'")
    assert linea["estado"] == "pendiente", "la línea se gastó antes de abrir"
    assert not [a for a in mundo.voz.registro if "esto no debe sonar" in (a.texto or "")]


def test_paquete_sin_receta_de_apertura_abre_y_ya_no_se_puede_reprogramar(nucleo, p, reloj):
    """Review de #104 (media): «ya se abrió» es `abierta_en`, no la tarea
    `apertura-{id}`; un paquete sin esa receta es válido y abre igual."""
    p.paquete.recetas.pop("apertura", None)
    tid, inicio = _turno_reprogramable(nucleo, reloj)
    nuevo = inicio + 25 * MINUTO
    _reprogramar(nucleo, p, "rep-sin-apertura", nuevo, "al_aire_en_espera")
    reloj.avanzar(inicio - reloj.ahora())
    _tick_con_conductor(nucleo, p)
    reloj.avanzar(nuevo - reloj.ahora())
    _tick_con_conductor(nucleo, p)
    s = p.fila.sesion_activa()
    assert s["abierta_en"] == nuevo
    assert p.db.uno("SELECT 1 FROM tareas WHERE clave_idempotencia = ?", (f"apertura-{s['id']}",)) is None
    with pytest.raises(Rechazado) as e:
        nucleo.programador.reprogramar("pixela", nuevo + 30 * MINUTO,
                                       modo="al_aire_en_espera", fin="mantener")
    assert e.value.codigo == "ya_en_vivo"


def test_cortar_durante_la_espera_no_dice_la_despedida(nucleo, p, reloj, mundo):
    """Review de #104 (baja): cortar antes de abrir no corre la receta de
    cierre completa; el show nunca abrió. Y (re-review): el corte sí limpia
    la sesión como `terminar_sesion` — pendientes canceladas, chat cancelado
    y encargos sin decir — y la escena pasa a DESPEDIDA sin la receta."""
    from vtshow.nucleo import chat as chat_nucleo
    tid, inicio = _turno_reprogramable(nucleo, reloj)
    nuevo = inicio + 25 * MINUTO
    _reprogramar(nucleo, p, "rep-corte-espera", nuevo, "al_aire_en_espera")
    reloj.avanzar(inicio - reloj.ahora())
    _tick_con_conductor(nucleo, p)
    s = p.fila.sesion_activa()
    assert s["espera_al_aire_en"] == inicio
    mundo.vaciar()
    assert mundo.escena.actual() == p.paquete.escenas["ESPERA"]
    # Trabajo encolado durante la espera, un mensaje de chat y un encargo:
    # nada de eso puede quedar vivo tras el corte.
    p.fila.encolar(tipo="linea", prioridad=1, origen="sistema", clave="linea-antes-del-corte",
                   texto="esto no suena", sesion_id=s["id"])
    chat_nucleo.encolar(p, texto="aviso que no sale", origen="manager", clave="chat-antes-del-corte",
                        sesion_id=s["id"])
    p.db.ejecutar("INSERT INTO pendientes_cierre (sesion_id, tipo, texto, creado_en) VALUES (?, 'decir', ?, ?)",
                  (s["id"], "felicita a ana al cierre", reloj.ahora()))
    r = nucleo.programador.cerrar_ahora("pixela", "el manager cortó el stream")
    assert r["estado"] == "cierre"
    assert p.sesion(r["sesion_id"])["estado"] == "cierre"
    assert p.db.valor("SELECT COUNT(*) FROM tareas WHERE clave_idempotencia LIKE 'cierre-%'") == 0
    assert p.db.valor("SELECT estado FROM tareas WHERE clave_idempotencia = 'linea-antes-del-corte'") == "cancelada"
    assert p.db.valor("SELECT estado FROM mensajes_chat WHERE clave_idempotencia LIKE 'chat-antes-del-corte%'") == "cancelado"
    assert p.db.valor("SELECT estado FROM pendientes_cierre WHERE sesion_id = ?", (s["id"],)) == "no_dicho"
    # La única tarea viva es la que pone la escena DESPEDIDA, sin receta de cierre.
    vivas = [f["clave_idempotencia"] for f in p.db.todos(
        "SELECT clave_idempotencia FROM tareas WHERE sesion_id = ? AND estado = 'pendiente'", (s["id"],))]
    assert vivas == [f"despedida-{s['id']}"]
    mundo.vaciar()
    assert mundo.escena.actual() == p.paquete.escenas["DESPEDIDA"]
    assert not [a for a in mundo.voz.registro if a.texto], "sin receta de cierre no se dice ninguna despedida"
    nucleo.programador.tick()
    assert p.sesion(s["id"])["estado"] == "terminada"
    assert nucleo.anfitrion.turno(tid)["estado"] == "terminado"


def test_un_corte_en_la_espera_al_aire_suspende_el_turno(nucleo, p, reloj, mundo):
    """Re-review del #112 sobre 9ffe9d5: un corte confirmado durante la espera al
    aire nunca cortaba la salida. La rama de `cerrar_ahora` para
    `al_aire_en_espera` no llamaba a `suspender_turno`: `estado_autonomia`
    seguía dando vigente:True/cortada:False a +1 s, +30 s y +5 min, y también
    después de que la sesión terminaba — el relé no cortaba nunca y Twitch
    seguía recibiendo hasta que vencía la autorización de la semana. Ahora esa
    rama también suspende, y la suspensión y el hueco empiezan en `aire_desde`
    (cuando el stream salió al aire en la escena de espera), no en el inicio
    programado."""
    tid, inicio = _turno_reprogramable(nucleo, reloj)
    nuevo = inicio + 25 * MINUTO
    _reprogramar(nucleo, p, "rep-corte-espera-suspende", nuevo, "al_aire_en_espera")
    reloj.avanzar(inicio - reloj.ahora())
    _tick_con_conductor(nucleo, p)
    s = p.fila.sesion_activa()
    assert s["espera_al_aire_en"] == inicio and s["abierta_en"] is None
    # Al aire en la escena de espera, antes del corte: autorizado y no cortado.
    antes = nucleo.anfitrion.estado_autonomia("pixela")
    assert antes["vigente"] is True and antes["cortada"] is False

    reloj.avanzar(5 * MINUTO)   # el corte llega 5 min después, en plena espera
    r = nucleo.programador.cerrar_ahora("pixela", "el manager cortó el stream")
    assert r["estado"] == "cierre"
    for avance in (SEGUNDO, 29 * SEGUNDO, 5 * MINUTO - 30 * SEGUNDO):
        reloj.avanzar(avance)   # +1 s, +30 s y +5 min desde el corte
        estado = nucleo.anfitrion.estado_autonomia("pixela")
        assert estado["cortada"] is True and estado["vigente"] is False, \
            f"tras el corte en la espera el relé seguiría mandando: {estado}"
    # La suspensión quedó registrada DESDE `aire_desde` y se sigue encontrando
    # por el turno: es la fuente en base de los topes del corte.
    susp = nucleo.anfitrion.suspension_de_turno("pixela", s["inicio_programado"], s["fin_programado"])
    assert susp is not None and susp["desde"] == inicio
    # Y sigue cortada cuando la sesión ya terminó: la suspensión dura lo que el cierre.
    mundo.vaciar()
    nucleo.programador.tick()
    assert p.sesion(s["id"])["estado"] == "terminada"
    estado = nucleo.anfitrion.estado_autonomia("pixela")
    assert estado["cortada"] is True and estado["vigente"] is False


def test_al_abrir_lo_encolado_en_la_espera_suena_despues_de_la_apertura(nucleo, p, reloj, mundo):
    """Re-review de #104: una alerta de sub (prioridad 0) que llega durante
    la espera no puede sonar antes que `apertura-{id}` (prioridad 4) al
    abrir: mientras la apertura no termine, la fila solo la sirve a ella."""
    tid, inicio = _turno_reprogramable(nucleo, reloj)
    nuevo = inicio + 25 * MINUTO
    _reprogramar(nucleo, p, "rep-alerta-espera", nuevo, "al_aire_en_espera")
    reloj.avanzar(inicio - reloj.ahora())
    _tick_con_conductor(nucleo, p)
    s = p.fila.sesion_activa()
    assert s["espera_al_aire_en"] == inicio and s["abierta_en"] is None
    p.fila.encolar(tipo="linea", prioridad=0, origen="alerta", clave="alerta-en-espera",
                   texto="¡gracias por la sub, en plena espera!", sesion_id=s["id"])
    mundo.vaciar()
    assert p.db.valor("SELECT estado FROM tareas WHERE clave_idempotencia = 'alerta-en-espera'") == "pendiente"

    reloj.avanzar(nuevo - reloj.ahora())
    _tick_con_conductor(nucleo, p)
    assert p.fila.sesion_activa()["abierta_en"] == nuevo
    hechas = mundo.vaciar()
    claves = [h["clave_idempotencia"] for h in hechas]
    assert claves[0] == f"apertura-{s['id']}", f"la primera tarea al abrir fue {claves[0]}, no la apertura"
    assert "alerta-en-espera" in claves and claves.index("alerta-en-espera") > 0
    assert p.db.valor("SELECT estado FROM tareas WHERE clave_idempotencia = 'alerta-en-espera'") == "hecha"
    textos = [a.texto for a in mundo.voz.registro if a.texto]
    assert textos and "gracias por la sub" not in textos[0]


def test_durante_la_espera_al_aire_la_salud_si_se_revisa(nucleo, p, reloj):
    """Re-review de #104: el `return` de la espera no puede saltarse
    `salud.revisar`: con el Conductor caído durante la espera (el stream
    está al aire) tiene que saltar la alarma de salud."""
    tid, inicio = _turno_reprogramable(nucleo, reloj)
    nuevo = inicio + 25 * MINUTO
    _reprogramar(nucleo, p, "rep-salud-espera", nuevo, "al_aire_en_espera")
    reloj.avanzar(inicio - reloj.ahora())
    _tick_con_conductor(nucleo, p)
    assert p.fila.sesion_activa()["espera_al_aire_en"] == inicio
    reloj.avanzar(3 * MINUTO)   # conductor: umbral de 60 s; ingesta: 90 s
    nucleo.programador.tick()   # sin conductor: nadie sondea la fila
    assert any("conductor sin trabajo real" in a["mensaje"] for a in p.salud.alarmas_abiertas())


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
