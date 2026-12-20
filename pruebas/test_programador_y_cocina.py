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
