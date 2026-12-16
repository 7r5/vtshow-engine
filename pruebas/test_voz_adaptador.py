"""La voz de verdad dentro del show: el Conductor la usa, el saludo sonidero suena con su filtro y ninguna frase se corta."""
import subprocess
import sys

import pytest

from vtshow.adaptadores.voz import (ReproductorFalso, ReproductorLocal, ReproductorMudo, VozReal,
                                    crear_reproductor)
from vtshow.errores import VozNoDisponible
from vtshow.nucleo import cerebro
from vtshow.reloj import SEGUNDO, RelojFalso
from vtshow.voz.servicio import ServicioVoz

from conftest import Mundo, cancion_en_fila, chat as escribir, en_vivo
from dobles_voz import VozDeTono, frecuencia_dominante
from test_sonidero import TRAMOS, sonidero

SONIDERA = {"tono": 0.40, "eco": [0.08, 0.03], "ganancia": 1.9}


def con_voz(m: Mundo, reloj, tmp_path, proveedor=None) -> ServicioVoz:
    """Cambia la voz falsa del mundo por la de verdad (con un proveedor de pruebas) sobre el mismo reloj."""
    servicio = ServicioVoz(proveedor or VozDeTono(), tmp_path / "cache", reloj=reloj)
    m.voz = VozReal(servicio, ReproductorFalso(reloj), reloj)
    return servicio


# ── el puerto ─────────────────────────────────────────────────────

@pytest.fixture
def voz(reloj, tmp_path):
    reproductor = ReproductorFalso(reloj)
    return VozReal(ServicioVoz(VozDeTono(), tmp_path), reproductor, reloj), reproductor


def verificar_terminado_solo_al_final(v, reloj):
    v.reproducir("t1", "Hola a todos los que nos ven")
    duracion = v.registro[0].dicho.duracion_ms
    assert duracion == 65 * 22 and v.estado("t1") == "sonando"
    reloj.avanzar(duracion - 1)
    assert v.estado("t1") == "sonando", "un milisegundo antes todavía no terminó"
    reloj.avanzar(1)
    assert v.estado("t1") == "terminado"


def test_la_voz_dice_terminado_solo_cuando_el_audio_sono_completo(voz, reloj):
    verificar_terminado_solo_al_final(voz[0], reloj)


def verificar_la_misma_clave_una_sola_vez(v, reproductor, reloj):
    v.reproducir("t1", "Hola a todos")
    v.reproducir("t1", "Hola a todos")            # un reintento mientras suena
    reloj.avanzar(10 * SEGUNDO)
    v.reproducir("t1", "Hola a todos")            # y otro cuando ya sonó
    assert len(reproductor.reproducidos) == 1 and v.veces_dicho("Hola a todos") == 1


def test_la_misma_clave_no_se_dice_dos_veces(voz, reloj):
    verificar_la_misma_clave_una_sola_vez(*voz, reloj)


def test_detener_corta_y_lo_deja_registrado(voz, reloj):
    v, _ = voz
    v.reproducir("t1", "Hola a todos los que nos ven")
    reloj.avanzar(500)
    v.detener()
    assert v.estado("t1") == "desconocido" and v.registro[0].cortado and v.veces_dicho("Hola a todos los que nos ven") == 0


def test_un_audio_que_no_se_pudo_hacer_es_un_error_y_no_suena_nada(reloj, tmp_path):
    reproductor = ReproductorFalso(reloj)
    v = VozReal(ServicioVoz(VozDeTono(fallas=1), tmp_path), reproductor, reloj)
    with pytest.raises(VozNoDisponible):
        v.reproducir("t1", "Hola a todos")
    assert reproductor.reproducidos == [] and v.estado("t1") == "desconocido" and v.registro == []


def test_el_filtro_y_sus_parametros_llegan_al_audio(voz):
    v, _ = voz
    v.reproducir("t1", "Hola a todos los que nos ven", "grave_eco", SONIDERA)
    dicho = v.registro[0].dicho
    assert dicho.filtro == "grave_eco" and abs(frecuencia_dominante(dicho.audio, 300, 1200) - 80) < 2


# ── la bocina de esta máquina ─────────────────────────────────────

@pytest.fixture
def audio_listo(tmp_path):
    return ServicioVoz(VozDeTono(), tmp_path).audio("Hola")


def reproductor_con(script: str, tmp_path) -> ReproductorLocal:
    return ReproductorLocal(comando=[sys.executable, "-c", script, "{archivo}"], carpeta=tmp_path / "wav")


def esperar(reproductor, clave, hasta=5.0):
    import time
    limite = time.monotonic() + hasta
    while reproductor.estado(clave) == "sonando" and time.monotonic() < limite:
        time.sleep(0.02)
    return reproductor.estado(clave)


def test_la_bocina_local_suena_hasta_que_el_reproductor_termina(audio_listo, tmp_path):
    (tmp_path / "wav").mkdir()
    r = reproductor_con("import sys, time, wave; wave.open(sys.argv[1]).close(); time.sleep(0.3)", tmp_path)
    r.iniciar("t1", audio_listo)
    assert r.estado("t1") == "sonando" and esperar(r, "t1") == "terminado"
    assert r.estado("t1") == "terminado", "y se queda terminado"


def test_si_el_reproductor_se_rinde_no_se_da_por_dicho(audio_listo, tmp_path):
    (tmp_path / "wav").mkdir()
    r = reproductor_con("import sys; sys.exit(3)", tmp_path)
    r.iniciar("t1", audio_listo)
    assert esperar(r, "t1") == "desconocido"


def test_detener_corta_la_bocina(audio_listo, tmp_path):
    (tmp_path / "wav").mkdir()
    r = reproductor_con("import time; time.sleep(30)", tmp_path)
    r.iniciar("t1", audio_listo)
    r.detener()
    assert r.estado("t1") == "desconocido"


def test_sin_bocina_se_cae_a_un_reproductor_mudo_que_deja_pasar_el_tiempo(monkeypatch, reloj):
    monkeypatch.setattr(ReproductorLocal, "_buscar", staticmethod(lambda: None))
    monkeypatch.setattr(sys, "platform", "linux")
    assert isinstance(crear_reproductor(reloj), ReproductorMudo)
    with pytest.raises(VozNoDisponible):
        crear_reproductor(reloj, "bocina")


# ── el Conductor con la voz de verdad ─────────────────────────────

def test_el_saludo_sonidero_suena_con_su_voz_y_cada_tramo_completo(p, reloj, tmp_path):
    m = Mundo(p, reloj)
    servicio = con_voz(m, reloj, tmp_path)
    en_vivo(p, reloj)
    tid = sonidero(p)
    m.vaciar()
    assert p.fila.detalle(tid)["estado"] == "hecha"

    anuncio, tramo1, tramo2 = m.voz.registro
    assert anuncio.filtro is None and anuncio.dicho.filtro is None, "el anuncio va con su voz normal"
    for tramo, texto in zip((tramo1, tramo2), TRAMOS.split("\n\n")):
        assert tramo.filtro == "grave_eco" and tramo.filtro_parametros == SONIDERA, "la voz sonidera aprobada, tal cual"
        audio = tramo.dicho.audio
        letras = sum(c.isalnum() for c in texto)
        assert audio.duracion_ms == 65 * letras + 500, "la frase entera y la cola del eco"
        assert abs(frecuencia_dominante(audio, 300, 1200) - 80) < 2, "grave al 60 %"
        assert audio.pico <= 31_000
        assert not tramo.cortado and tramo.fin - tramo.inicio == audio.duracion_ms, "sonó hasta el último milisegundo"
        subidas = [r for r in m.escena.historial_volumen if r[1] == 1.0 and tramo.inicio < r[0] < tramo.fin]
        assert subidas == [], "la música no sube hasta que termina de hablar"
    assert servicio.llamadas_al_proveedor == 3 and len(m.voz.registro) == 3


def test_el_mismo_saludo_otra_vez_sale_de_la_cache(p, reloj, tmp_path):
    m = Mundo(p, reloj)
    servicio = con_voz(m, reloj, tmp_path)
    en_vivo(p, reloj)
    sonidero(p, clave="s1")
    m.vaciar()
    pagadas = servicio.llamadas_al_proveedor
    sonidero(p, clave="s2")
    m.vaciar()
    assert servicio.llamadas_al_proveedor == pagadas, "lo que ya se dijo no se vuelve a pagar"
    assert all(d.dicho.desde_cache for d in m.voz.registro[3:])


def test_una_cancion_con_la_voz_real_presenta_y_canta(p, reloj, tmp_path):
    m = Mundo(p, reloj)
    con_voz(m, reloj, tmp_path)
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj)
    m.vaciar()
    assert p.fila.detalle(tid)["estado"] == "hecha"
    presentacion = m.voz.registro[0]
    canto = next(t for t, n in m.escena.historial if n == "CANTO")
    assert presentacion.fin <= canto and not presentacion.cortado, "la presentación suena completa antes de cantar"


def test_si_la_voz_no_puede_la_linea_del_cerebro_falla_con_su_motivo(p, reloj, tmp_path):
    m = Mundo(p, reloj)
    con_voz(m, reloj, tmp_path, VozDeTono(fallas=99))
    en_vivo(p, reloj)
    a = escribir(p, "ana", "¿tienes redes?")["interaccion_id"]
    m.vaciar()
    tid = cerebro.proponer(p, texto="¡Claro! Búscame en Instagram, ahí subo de todo.", atiende=[a], clave="k1", intento=2)
    m.vaciar()
    t = p.fila.detalle(tid)
    assert t["estado"] == "fallida" and "la voz no pudo decir la línea: voz_proveedor_caido" in t["error"]
    assert m.voz.registro == [], "no sonó nada a medias ni otra cosa en su lugar"


def test_si_la_voz_no_puede_un_paso_se_reintenta_y_luego_falla_con_alarma(p, reloj, tmp_path):
    m = Mundo(p, reloj)
    proveedor = VozDeTono(fallas=99)
    con_voz(m, reloj, tmp_path, proveedor)
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj)
    m.vaciar()
    assert p.fila.detalle(tid)["estado"] == "fallida" and len(proveedor.textos) >= 2, "se reintentó"
    assert any("la voz no pudo decir la línea" in a["mensaje"] for a in p.salud.alarmas_abiertas())
    assert m.escena.actual() == "EN VIVO", "y el stream no se queda en otra escena"


def test_la_voz_que_vuelve_a_la_segunda_deja_la_linea_dicha_una_sola_vez(p, reloj, tmp_path):
    m = Mundo(p, reloj)
    con_voz(m, reloj, tmp_path, VozDeTono(fallas=1))
    en_vivo(p, reloj)
    tid = cancion_en_fila(p, reloj)
    m.vaciar()
    assert p.fila.detalle(tid)["estado"] == "hecha"
    textos = [d.texto for d in m.voz.registro]
    assert len(textos) == len(set(textos)), "ninguna línea se dijo dos veces"


@pytest.mark.parametrize("n, momento", [(7, "empezado"), (7, "hecho"), (10, "hecho"), (11, "empezado")])
def test_si_se_cae_el_conductor_en_un_tramo_la_frase_no_se_repite_al_retomar(p, reloj, tmp_path, n, momento):
    from vtshow.conductor import ConductorCaido
    from vtshow.nucleo.fila import LEASE_MS
    m = Mundo(p, reloj)
    con_voz(m, reloj, tmp_path)
    en_vivo(p, reloj)
    tid = sonidero(p)
    with pytest.raises(ConductorCaido):
        m.conductor(dueno="c1", falla=(n, momento)).ejecutar_una()
    reloj.avanzar(LEASE_MS + SEGUNDO)
    p.fila.recuperar()
    m.conductor(dueno="c2").ejecutar_una()
    assert p.fila.detalle(tid)["estado"] == "hecha"
    for tramo in TRAMOS.split("\n\n"):
        assert m.voz.veces_dicho(tramo) == 1, "cada tramo se dijo una sola vez"
