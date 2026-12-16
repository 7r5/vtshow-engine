"""Pedidos de canción en lenguaje natural (como el sistema actual, orden del manager 2026-12-08).

«quiero que cantes X de Y» crea el pedido; lo que no es pedido claro sigue al
Cerebro como plática. Reglas portadas del Director: sin duplicados, lo que ya
cantó hoy no se repite, 5 min entre pedidos y a lo más 2 pendientes por fan.
"""
import pytest

from vtshow.nucleo import cerebro, pedidos, ritmo
from vtshow.nucleo.pedidos import detectar, partir
from vtshow.reloj import MINUTO, SEGUNDO

from conftest import cancion_en_fila, chat, en_vivo


@pytest.mark.parametrize("mensaje, pedido", [
    ("quiero que cantes Amor eterno de Rocío Dúrcal", "Amor eterno de Rocío Dúrcal"),
    ("Pixela, ¿te avientas Pilates?", "Pilates"),
    ("me gustaría escuchar Eres mía de Romeo Santos", "Eres mía de Romeo Santos"),
    ("quisiera oír Eres mía, porfa pixela", "Eres mía"),
    ("cántame La Bikina porfa", "La Bikina"),
    ("¿puedes cantar Bésame mucho?", "Bésame mucho"),
    ("canta la de Si nos dejan", "Si nos dejan"),
    ("un cover de Creep de Radiohead", "Creep de Radiohead"),
    ("karaoke de Mi Gente", "Mi Gente"),
    ("¿te sabes Pilates?", "Pilates"),
    ("pon la canción de Amor eterno", "Amor eterno"),
    ("échate El Rey", "El Rey"),
    ("!cancion Amor eterno", "Amor eterno"),          # el comando viejo sigue sirviendo
    ("canta esta https://youtu.be/abc123", "https://youtu.be/abc123"),
])
def test_pedidos_en_lenguaje_natural(mensaje, pedido):
    assert detectar(mensaje, "Pixela") == pedido


@pytest.mark.parametrize("mensaje", [
    "me encanta como cantas",
    "qué bien cantas pixela",
    "cantabas mejor ayer",
    "esa canción es hermosa",
    "la canción de ayer estuvo genial",
    "¿vas a cantar hoy?",
    "¿cantas?",
    "canta bonito",
    "canta algo",
    "quiero que cantes otra",
    "canta una de Juan Gabriel",          # sin título: ella pregunta cuál, como plática
    "échate una de Vicente",
    "¿te sabes alguna de Juan Gabriel?",
    "te sabes muchas canciones jaja",
    "hola, soy fan09",
])
def test_lo_que_no_es_pedido_sigue_como_platica(mensaje):
    assert detectar(mensaje, "Pixela") is None


def test_titulo_y_artista():
    assert partir(detectar("quiero que cantes Amor eterno de Rocío Dúrcal")) == ("Amor eterno", "Rocío Dúrcal")


def test_el_pedido_en_natural_llega_a_la_cocina_con_acuse_por_su_nombre(nucleo, p, reloj):
    en_vivo(p, reloj)
    chat(p, "ana", "Pixela, quiero que cantes Amor eterno de Rocío Dúrcal")
    c = p.db.uno("SELECT titulo, artista, estado FROM canciones")
    assert (c["titulo"], c["artista"], c["estado"]) == ("Amor eterno", "Rocío Dúrcal", "en_cocina")
    acuse = p.db.valor("SELECT texto FROM tareas WHERE tipo = 'linea'")
    assert "ana" in acuse and "Amor eterno" in acuse
    assert nucleo.anfitrion.cocina_tomar("pc") is not None


def test_el_cerebro_no_responde_aparte_un_pedido(p, reloj):
    en_vivo(p, reloj)
    pedido = chat(p, "ana", "¿te avientas Pilates?")["interaccion_id"]
    platica = chat(p, "beto", "canta una de Juan Gabriel")["interaccion_id"]
    vistos = [m["id"] for m in cerebro.contexto(p)["mensajes"]]
    assert pedido not in vistos and platica in vistos


def test_con_mucha_gente_el_pedido_no_se_pierde(p, reloj):
    en_vivo(p, reloj)
    for i in range(14):
        chat(p, f"fan{i % 7}", f"comentario {i} del juego")
        reloj.avanzar(3 * SEGUNDO)
    assert ritmo.medir(p).modo == "concurrido"
    chat(p, "ana", "me gustaría escuchar Eres mía de Romeo Santos")
    assert p.db.valor("SELECT titulo FROM canciones") == "Eres mía"


def test_lo_que_ya_esta_en_camino_no_se_duplica(p, reloj):
    en_vivo(p, reloj)
    chat(p, "ana", "cántame Pilates")
    chat(p, "beto", "quiero escuchar pilates!!")
    assert p.db.valor("SELECT COUNT(*) FROM canciones") == 1
    assert p.db.valor("SELECT COUNT(*) FROM pedidos_cancion") == 1
    assert any("ya está en la fila" in t for t in (r["texto"] or "" for r in p.db.todos("SELECT texto FROM tareas")))


def test_lo_que_ya_canto_hoy_no_se_repite(p, reloj, mundo):
    en_vivo(p, reloj)
    cancion_en_fila(p, reloj, "Pilates")
    mundo.vaciar()
    chat(p, "ana", "¿te avientas Pilates?")
    assert p.db.valor("SELECT COUNT(*) FROM pedidos_cancion") == 1
    assert any("ya la canté hoy" in t for t in (r["texto"] or "" for r in p.db.todos("SELECT texto FROM tareas")))


def test_lo_cocinado_otro_dia_se_canta_sin_volver_a_cocinar(nucleo, p, reloj, mundo):
    en_vivo(p, reloj)
    cancion_en_fila(p, reloj, "Pilates")
    mundo.vaciar()
    nucleo.programador.terminar_sesion(p, p.fila.sesion_activa()["id"], "fin")
    reloj.avanzar(24 * 60 * MINUTO)
    en_vivo(p, reloj)
    trabajos = nucleo.anfitrion.db.valor("SELECT COUNT(*) FROM trabajos_cocina")
    chat(p, "ana", "¿te avientas Pilates?")
    assert nucleo.anfitrion.db.valor("SELECT COUNT(*) FROM trabajos_cocina") == trabajos, "ya estaba cocinada"
    assert p.db.valor("SELECT COUNT(*) FROM canciones") == 1
    mundo.vaciar()
    assert p.db.valor("SELECT COUNT(*) FROM pedidos_cancion WHERE estado = 'cantada'") == 2


def test_cada_fan_espera_cinco_minutos_entre_pedidos(p, reloj):
    en_vivo(p, reloj)
    chat(p, "ana", "cántame Pilates")
    otro = chat(p, "ana", "cántame La Bikina")["interaccion_id"]
    assert p.db.valor("SELECT COUNT(*) FROM pedidos_cancion") == 1
    assert p.db.valor("SELECT estado_atencion FROM interacciones WHERE id = ?", (otro,)) == "ignorado", \
        "en silencio: el Cerebro no le promete nada"
    reloj.avanzar(pedidos.COOLDOWN_PEDIDO_MS)
    chat(p, "ana", "cántame La Bikina")
    assert p.db.valor("SELECT COUNT(*) FROM pedidos_cancion") == 2


def test_a_lo_mas_dos_pendientes_por_fan(p, reloj):
    en_vivo(p, reloj)
    for titulo in ("Pilates", "La Bikina", "Bésame mucho"):
        chat(p, "ana", f"cántame {titulo}")
        reloj.avanzar(pedidos.COOLDOWN_PEDIDO_MS)
    assert p.db.valor("SELECT COUNT(*) FROM pedidos_cancion") == 2
    assert any("ya tienes dos" in t for t in (r["texto"] or "" for r in p.db.todos("SELECT texto FROM tareas")))


def test_el_manager_no_tiene_limites(p, reloj):
    en_vivo(p, reloj)
    for titulo in ("Pilates", "La Bikina", "Bésame mucho"):
        chat(p, "7r5gg", f"cántame {titulo}", uid="tw-7r5")
    assert p.db.valor("SELECT COUNT(*) FROM pedidos_cancion") == 3
