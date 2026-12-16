"""Saludo sonidero: mezcla en vivo de la música y la voz de sonidera, verificada."""
import hashlib

import pytest

from vtshow.conductor import ConductorCaido
from vtshow.db import Base, migrar
from vtshow.db.migraciones import _archivos
from vtshow.nucleo import cerebro
from vtshow.nucleo.fila import LEASE_MS
from vtshow.recetas import RecetaInvalida, parsear
from vtshow.reloj import SEGUNDO

from conftest import Mundo, chat, en_vivo

TRAMOS = "Saludos para toda la familia de Pepe allá en Iztapalapa.\n\nY un saludo para su primo el Güero."


def sonidero(p, clave="s1", texto=TRAMOS, para="Pepe"):
    r = p.app.comandos["pixela"].recibir(clave=clave, comando="saludo_sonidero", args={"para": para, "texto": texto})
    assert r["estado"] == "hecho", r
    return r["resultado"]["tarea_id"]


def test_la_mezcla_sigue_la_receta(p, reloj):
    m = Mundo(p, reloj)
    en_vivo(p, reloj)
    tid = sonidero(p)
    inicio = reloj.ahora()
    m.vaciar()
    assert p.fila.detalle(tid)["estado"] == "hecha"

    anuncio, tramo1, tramo2 = [a for a in m.voz.registro]
    assert anuncio.filtro is None and "Pepe" in anuncio.texto, "el anuncio va con su voz normal"
    assert tramo1.filtro == tramo2.filtro == "grave_eco", "los tramos van con voz de sonidera"
    assert tramo1.filtro_parametros == {"tono": 0.40, "eco": [0.08, 0.03], "ganancia": 1.9}, \
        "la voz sonidera aprobada: grave al 60 %, eco 0.08/0.03, ganancia 1.9"

    rampas = m.escena.historial_volumen
    assert rampas[0][1:] == (1.0, 3000), "sube al máximo en 3 segundos"
    for audio in (tramo1, tramo2):
        assert m.escena.volumen_en(audio.inicio) == 0.7, "habla con la música al 70 %"
        siguiente = next(r for r in rampas if r[0] >= audio.fin)
        assert siguiente[1] == 1.0 and siguiente[0] - audio.fin < SEGUNDO, "al terminar de hablar vuelve a subir"
    assert rampas[-1][1] == 0.0 and not m.escena.musica_activa(), "al final la música se apaga"
    assert [n for _, n in m.escena.historial][-2:] == ["SONIDERA", "EN VIVO"]
    assert m.escena.musicas_iniciadas[0][0] >= anuncio.fin, "la pista entra cuando termina el anuncio, no antes"
    arriba = rampas[0][0] + 3 * SEGUNDO
    assert 20 * SEGUNDO <= tramo1.inicio - arriba < 23 * SEGUNDO, "unos 20 s de música sola antes de hablar"
    assert reloj.ahora() - inicio < 90 * SEGUNDO


def test_si_el_volumen_no_responde_se_apaga_la_musica_y_se_regresa(p, reloj):
    m = Mundo(p, reloj, volumen_rebelde=True)
    en_vivo(p, reloj)
    tid = sonidero(p)
    m.vaciar()
    assert p.fila.detalle(tid)["estado"] == "fallida"
    assert not m.escena.musica_activa() and m.escena.actual() == "EN VIVO"
    assert any("falló en el paso" in a["mensaje"] for a in p.salud.alarmas_abiertas())


@pytest.mark.parametrize("n, momento", [(3, "hecho"), (5, "empezado"), (7, "hecho"), (8, "empezado"), (11, "hecho")])
def test_una_caida_a_media_mezcla_no_reinicia_la_pista_ni_repite_tramos(p, reloj, n, momento):
    m = Mundo(p, reloj)
    en_vivo(p, reloj)
    tid = sonidero(p)
    with pytest.raises(ConductorCaido):
        m.conductor(dueno="c1", falla=(n, momento)).ejecutar_una()
    reloj.avanzar(LEASE_MS + SEGUNDO)
    p.fila.recuperar()
    m.conductor(dueno="c2").ejecutar_una()
    assert p.fila.detalle(tid)["estado"] == "hecha"
    assert len(m.escena.musicas_iniciadas) == 1, "la pista no vuelve a empezar"
    for tramo in TRAMOS.split("\n\n"):
        assert m.voz.veces_dicho(tramo) == 1


def test_el_comando_filtra_el_saludo(datos, personajes_dir, reloj):
    from conftest import poner_secretos
    from vtshow.nucleo.app import Nucleo
    poner_secretos(datos, "pixela", {"terminos_protegidos": ["Fulano Verdadero"]})
    n = Nucleo(datos=datos, personajes_dir=personajes_dir, reloj=reloj)
    p = n.alta_personaje("pixela")
    en_vivo(p, reloj)
    r = n.comandos["pixela"].recibir(clave="x", comando="saludo_sonidero",
                                   args={"para": "Pepe", "texto": "Saludos de parte de Fulano Verdadero."})
    assert r["estado"] == "rechazado" and r["resultado"]["codigo"] == "filtro_salida"


def test_un_parrafo_es_un_tramo(p, reloj):
    en_vivo(p, reloj)
    tid = sonidero(p, texto="Uno.\n\nDos.\n\nTres.")
    decires = [x for x in p.fila.detalle(tid)["pasos"] if x["tipo"] == "decir"]
    assert [d["texto"] for d in decires[1:]] == ["Uno.", "Dos.", "Tres."]


def test_el_sonidero_cuenta_para_el_candado_de_filtros(p, reloj):
    en_vivo(p, reloj)
    sonidero(p)
    Mundo(p, reloj).vaciar()
    iid = chat(p, "ana", "jaja")["interaccion_id"]
    tid = cerebro.proponer(p, texto="Bip. Modo robot activado.", clave="cb", atiende=[iid], emocion="cibernetica")
    assert p.fila.detalle(tid)["payload"]["emocion"] == "pensando"


@pytest.mark.parametrize("texto, error", [
    ("1. repetir: tramo en tramos\n2. pausa: 1s\n", "necesita pasos con guion"),
    ("1. escena: CANTO [voz: sonidera]\n", "solo aplica a «decir»"),
    ("1. volumen: 150%\n", "0 a 100"),
    ("1. repetir: tramos\n    - pausa: 1s\n", "tramo en tramos"),
    ("1. repetir: a en b\n    - repetir: c en d\n", "no puede ir dentro"),
])
def test_recetas_de_mezcla_mal_escritas(texto, error):
    with pytest.raises(RecetaInvalida, match=error):
        parsear(texto, "x")


def test_la_migracion_conserva_los_pasos_existentes(tmp_path):
    """Una base con datos de antes de 0004 se actualiza sin perder pasos ni reglas."""
    b = Base(tmp_path / "vieja.db")
    b.ejecutar("CREATE TABLE _migraciones (version TEXT PRIMARY KEY, sha256 TEXT NOT NULL, "
               "aplicada_en INTEGER NOT NULL) STRICT")
    for version, sql in _archivos("personaje"):
        if version >= "0004":
            break
        b.script(sql)
        b.ejecutar("INSERT INTO _migraciones VALUES (?, ?, 1)", (version, hashlib.sha256(sql.encode()).hexdigest()))
    b.ejecutar("INSERT INTO sesiones (id, estado, inicio_programado, fin_programado, creada_en) VALUES (1,'en_vivo',1,2,1)")
    b.ejecutar("INSERT INTO tareas (id, sesion_id, tipo, prioridad, origen, clave_idempotencia, receta, encolada_en) "
               "VALUES (1, 1, 'seccion', 3, 'receta', 'k', 'x', 1)")
    b.ejecutar("INSERT INTO pasos (tarea_id, n, tipo, texto) VALUES (1, 1, 'decir', 'hola'), (1, 2, 'pausa', NULL)")
    assert migrar(b, "personaje", 2)[0] == "0004_pasos_de_musica"
    assert b.valor("SELECT COUNT(*) FROM pasos") == 2
    from vtshow.errores import InvarianteRota
    with pytest.raises(InvarianteRota):
        b.ejecutar("UPDATE pasos SET estado = 'en_curso' WHERE n = 2")  # el trigger de orden sigue vivo
    b.ejecutar("INSERT INTO pasos (tarea_id, n, tipo, parametros) VALUES (1, 3, 'volumen', '{\"nivel\": 0.7}')")
    with pytest.raises(InvarianteRota):
        b.ejecutar("INSERT INTO pasos (tarea_id, n, tipo, parametros) VALUES (1, 4, 'volumen', '{\"nivel\": 7}')")


def test_la_voz_sonidera_nunca_se_degrada_ni_pierde_su_sonido(p, reloj):
    """Aunque acabe de salir otra línea con filtro, la sonidera suena con sus parámetros completos."""
    from conftest import chat
    from vtshow.nucleo import cerebro
    en_vivo(p, reloj)
    iid = chat(p, "fan", "modo robot!")["interaccion_id"]
    cerebro.proponer(p, texto="Bip. Modo robot activado.", clave="cb", atiende=[iid], emocion="cibernetica")
    tid = sonidero(p, clave="s-degr")
    m = Mundo(p, reloj)
    m.vaciar()
    assert p.fila.detalle(tid)["estado"] == "hecha"
    tramos = [a for a in m.voz.registro if a.filtro == "grave_eco"]
    assert len(tramos) == 2
    assert all(a.filtro_parametros == {"tono": 0.40, "eco": [0.08, 0.03], "ganancia": 1.9} for a in tramos)
