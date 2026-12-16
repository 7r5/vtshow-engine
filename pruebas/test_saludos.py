"""Saludos garantizados: por nombre, una vez por sesión, también tras reiniciar."""
from vtshow.db import de_json
from vtshow.nucleo.app import Nucleo
from vtshow.reloj import MINUTO

from conftest import cancion_en_fila, chat, en_vivo, poner_secretos


def saludos_hechos(p):
    return [t for t in p.db.todos("SELECT * FROM tareas WHERE tipo = 'saludo' ORDER BY id")]


def test_cada_quien_se_saluda_por_su_nombre_una_vez(p, reloj, mundo):
    en_vivo(p, reloj)
    chat(p, "ana", "hola")
    mundo.vaciar()
    chat(p, "ana", "sigo aquí")
    chat(p, "ana", "¿me oyes?")
    mundo.vaciar()
    dichos = [a.texto for a in mundo.voz.registro if "ana" in a.texto]
    assert len([d for d in dichos if "bienvenid" in d.lower() or "hola" in d.lower()]) == 1


def test_la_misma_persona_en_dos_redes_se_saluda_una_vez(p, reloj, mundo):
    en_vivo(p, reloj)
    id_tw, _ = p.comunidad.identidad("twitch", "tw-ana", "ana")
    id_yt, _ = p.comunidad.identidad("youtube", "yt-ana", "ana_yt")
    p.comunidad.vincular(id_tw, id_yt, "confirmado", "lo confirmó en el chat", "muse")
    chat(p, "ana", "hola desde twitch", red="twitch", uid="tw-ana")
    chat(p, "ana_yt", "hola desde youtube", red="youtube", uid="yt-ana")
    assert p.db.valor("SELECT COUNT(*) FROM llegadas") == 1


def test_llegadas_seguidas_se_agrupan_en_un_saludo(p, reloj):
    en_vivo(p, reloj)
    for nombre in ["ana", "beto", "caro", "dani", "eli"]:
        chat(p, nombre, "hola")
    saludos = saludos_hechos(p)
    assert len(saludos) == 2
    assert len(de_json(saludos[0]["payload"])["personas"]) == 4
    assert "ana" in saludos[0]["texto"] and "dani" in saludos[0]["texto"]


def test_quien_llega_a_media_cancion_se_saluda_al_terminarla_y_antes_de_la_siguiente(p, reloj, mundo):
    en_vivo(p, reloj)
    primera = cancion_en_fila(p, reloj, "Primera")
    segunda = cancion_en_fila(p, reloj, "Segunda")
    reloj.en(reloj.ahora() + MINUTO, lambda: chat(p, "ana", "¡llegué!"))
    orden = [t["id"] for t in mundo.vaciar()]
    saludo = p.db.valor("SELECT id FROM tareas WHERE tipo = 'saludo'")
    assert orden.index(primera) < orden.index(saludo) < orden.index(segunda)


def test_reiniciar_el_nucleo_no_repite_ni_pierde_saludos(datos, personajes_dir, reloj, nucleo, p, mundo):
    en_vivo(p, reloj)
    chat(p, "ana", "hola")
    mundo.vaciar()
    chat(p, "beto", "hola")  # llega justo antes del reinicio

    reiniciado = Nucleo(datos=datos, personajes_dir=personajes_dir, reloj=reloj)
    p2 = reiniciado.personaje("pixela")
    chat(p2, "ana", "volví")
    from conftest import Mundo
    Mundo(p2, reloj).vaciar()
    assert p2.db.valor("SELECT COUNT(*) FROM llegadas") == 2
    assert p2.db.valor("SELECT COUNT(*) FROM llegadas WHERE saludada_en IS NULL") == 0
    assert p2.db.valor("SELECT COUNT(*) FROM tareas WHERE tipo = 'saludo' AND estado = 'hecha'") == 2


def test_un_saludo_que_caduco_libera_a_la_persona(p, reloj):
    en_vivo(p, reloj)
    chat(p, "ana", "hola")
    reloj.avanzar(20 * MINUTO)
    p.fila.recuperar()
    assert p.db.valor("SELECT saludo_tarea_id FROM llegadas") is None


def test_cumpleanos_se_felicita_al_llegar(p, reloj):
    en_vivo(p, reloj)
    from datetime import datetime
    hoy = datetime.fromtimestamp(reloj.ahora() / 1000, p.paquete.tz)
    _, pid = p.comunidad.identidad("twitch", "twitch-ana", "ana")
    p.comunidad.poner_cumpleanos(pid, hoy.day, hoy.month)
    chat(p, "ana", "hola")
    texto = p.db.valor("SELECT texto FROM tareas WHERE tipo = 'saludo'")
    assert "cumpleaños" in texto and "ana" in texto


def test_un_nombre_que_no_pasa_el_filtro_recibe_saludo_generico(datos, personajes_dir, reloj):
    poner_secretos(datos, "pixela", {"terminos_protegidos": ["Fulano Real"]})
    n = Nucleo(datos=datos, personajes_dir=personajes_dir, reloj=reloj)
    p = n.alta_personaje("pixela")
    en_vivo(p, reloj)
    chat(p, "Fulano Real", "hola")
    texto = p.db.valor("SELECT texto FROM tareas WHERE tipo = 'saludo'")
    assert "Fulano" not in texto and texto == "¡Hola! Bienvenido al stream."


def test_la_cuenta_propia_no_se_saluda(p, reloj):
    en_vivo(p, reloj)
    _, pid = p.comunidad.identidad("twitch", "twitch-propia", "propia")
    p.comunidad.poner_rol(pid, "propia")
    chat(p, "propia", "probando", uid="twitch-propia")
    assert p.db.valor("SELECT COUNT(*) FROM llegadas") == 0
