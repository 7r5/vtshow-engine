"""#174: una canción es una sola entrada del catálogo.

Visto el 2026-12-22: cada vez que se volvía a pedir una canción nacía otra fila (una llegó a seis), y la que
el manager borró volvió a sonar sola por un duplicado que había quedado vivo.
"""
import pytest

from vtshow.nucleo import pedidos
from vtshow.reloj import MINUTO

from conftest import Mundo, chat, en_vivo, pasar_gracia

LINK = "https://youtu.be/abc123"
OTRO = "https://youtu.be/xyz789"


def pedir(p, titulo="Duele el amor", artista="Alguien", url=None, cuando="ya") -> int:
    pid = pedidos.desde_manager(p, titulo=titulo, artista=artista, url=url, cuando=cuando, comando_id=None)
    return p.db.valor("SELECT cancion_id FROM pedidos_cancion WHERE id = ?", (pid,))


def entregar(p, cid) -> None:
    pedidos.cancion_lista(p, cid, archivo_ref=f"canciones/{cid}.mp3", sha256="a" * 64, duracion_ms=3 * MINUTO)


def entradas(p) -> list[tuple]:
    return [(c["id"], c["estado"]) for c in p.db.todos("SELECT id, estado FROM canciones ORDER BY id")]


def estados_de_pedidos(p) -> list[tuple]:
    return [(x["cancion_id"], x["estado"]) for x in
            p.db.todos("SELECT cancion_id, estado FROM pedidos_cancion ORDER BY id")]


def tareas(p) -> list[str]:
    return [t["estado"] for t in p.db.todos("SELECT estado FROM tareas WHERE tipo = 'cancion' ORDER BY id")]


def comando(p, nombre, **args):
    comando.n = getattr(comando, "n", 0) + 1
    return p.app.comandos["pixela"].recibir(clave=f"cat-{comando.n}", comando=nombre, args=args)


def vaciar(p, reloj) -> None:
    pasar_gracia(p, reloj)
    Mundo(p, reloj).vaciar()


def test_pedir_dos_veces_la_misma_cancion_deja_una_sola_entrada(nucleo, p, reloj):
    en_vivo(p, reloj)
    a = pedir(p, cuando="entre_bloques")
    b = pedir(p, titulo="DUELE EL AMOR", artista=None)
    assert a == b and entradas(p) == [(a, "en_cocina")]
    assert nucleo.anfitrion.db.valor("SELECT COUNT(*) FROM trabajos_cocina") == 1
    assert nucleo.anfitrion.db.valor("SELECT prioridad FROM trabajos_cocina") == 1
    entregar(p, a)
    assert tareas(p) == ["pendiente"]
    vaciar(p, reloj)
    assert tareas(p) == ["hecha"] and estados_de_pedidos(p) == [(a, "cantada"), (a, "cantada")]


def test_lo_que_pide_el_manager_adelanta_a_lo_que_ya_pidio_el_chat(nucleo, p, reloj):
    en_vivo(p, reloj)
    chat(p, "ana", "quiero que cantes Duele el amor")
    assert nucleo.anfitrion.db.valor("SELECT prioridad FROM trabajos_cocina") == 5
    cid = pedir(p)
    assert nucleo.anfitrion.db.valor("SELECT prioridad FROM trabajos_cocina") == 1
    entregar(p, cid)
    assert p.db.valor("SELECT prioridad FROM tareas WHERE tipo = 'cancion'") == 2, "«ya», no «entre bloques»"


def test_pedirla_ya_adelanta_la_que_esperaba_en_la_fila(p, reloj):
    en_vivo(p, reloj)
    cid = pedir(p, cuando="entre_bloques")
    entregar(p, cid)
    assert p.db.valor("SELECT prioridad FROM tareas WHERE tipo = 'cancion'") == 3
    assert pedir(p, cuando="ya") == cid
    assert p.db.valor("SELECT prioridad FROM tareas WHERE tipo = 'cancion'") == 2 and tareas(p) == ["pendiente"]


def test_el_mismo_titulo_de_otro_artista_es_otra_cancion(p, reloj):
    assert pedir(p, artista="Uno") != pedir(p, artista="Dos")


def test_un_link_repetido_con_otro_titulo_no_funde_dos_canciones(p, reloj):
    assert pedir(p, titulo="Una", url=LINK) != pedir(p, titulo="Otra", url=LINK)


def test_dos_que_solo_mandan_el_mismo_link_comparten_entrada(p, reloj):
    en_vivo(p, reloj)
    chat(p, "ana", f"cántame esta {LINK}")
    chat(p, "beto", f"cántame esta {LINK}")
    chat(p, "caro", f"cántame esta {OTRO}")
    assert [c["fuente_url"] for c in p.db.todos("SELECT fuente_url FROM canciones ORDER BY id")] == [LINK, OTRO]


def test_la_que_fallo_se_vuelve_a_intentar_en_la_misma_entrada(nucleo, p, reloj):
    en_vivo(p, reloj)
    cid = pedir(p)
    t = nucleo.anfitrion.cocina_tomar("pc")
    nucleo.cocina_resultado(t["id"], "pc", ok=False, error="la descarga rebotó")
    assert entradas(p) == [(cid, "fallida")]

    chat(p, "ana", "quiero que cantes Duele el amor")
    assert entradas(p) == [(cid, "en_cocina")]
    nuevo = nucleo.anfitrion.cocina_tomar("pc")
    assert nuevo["cancion_ref"] == cid and nuevo["id"] != t["id"]
    entregar(p, cid)
    assert {e for _, e in estados_de_pedidos(p)} == {"lista"}, "también se atiende el pedido que se quedó colgado"


def test_la_que_ya_esta_lista_no_se_vuelve_a_cocinar(nucleo, p, reloj):
    en_vivo(p, reloj)
    cid = pedir(p)
    entregar(p, cid)
    vaciar(p, reloj)
    assert pedir(p) == cid
    assert nucleo.anfitrion.db.valor("SELECT COUNT(*) FROM trabajos_cocina") == 1
    assert tareas(p) == ["hecha", "pendiente"], "el manager la puede pedir otra vez aunque ya haya sonado"
    vaciar(p, reloj)
    assert tareas(p) == ["hecha", "hecha"]


def test_otro_link_del_manager_es_otra_version_que_reemplaza_a_la_anterior(p, reloj):
    en_vivo(p, reloj)
    vieja = pedir(p, url=LINK, cuando="entre_bloques")
    entregar(p, vieja)
    nueva = pedir(p, artista=None, url=OTRO)
    assert nueva != vieja and entradas(p) == [(vieja, "lista"), (nueva, "en_cocina")]
    assert p.db.valor("SELECT artista FROM canciones WHERE id = ?", (nueva,)) == "Alguien"

    entregar(p, nueva)
    assert entradas(p) == [(vieja, "descartada"), (nueva, "lista")]
    assert {c for c, _ in estados_de_pedidos(p)} == {nueva}
    assert tareas(p) == ["cancelada", "pendiente"], "la vieja que esperaba en la fila ya no suena"
    vaciar(p, reloj)
    assert tareas(p) == ["cancelada", "hecha"]


def test_borrar_se_lleva_los_duplicados_y_el_chat_no_la_revive(nucleo, p, reloj):
    en_vivo(p, reloj)
    a = pedir(p)
    entregar(p, a)
    # los duplicados que ya había en el catálogo antes de esto
    p.db.ejecutar("INSERT INTO canciones (titulo, artista, estado, creada_en) VALUES ('Duele el Amor', NULL, "
                  "'fallida', ?)", (reloj.ahora(),))

    r = comando(p, "borrar_cancion", titulo="duele el amor")
    assert r["estado"] == "hecho" and len(r["resultado"]["borradas"]) == 2
    assert {e for _, e in entradas(p)} == {"descartada"}
    assert estados_de_pedidos(p) == [(a, "descartada")] and tareas(p) == ["cancelada"]

    pedido = chat(p, "ana", "quiero que cantes Duele el amor")
    assert len(entradas(p)) == 2 and len(estados_de_pedidos(p)) == 1
    assert p.db.valor("SELECT estado_atencion FROM interacciones WHERE id = ?",
                      (pedido["interaccion_id"],)) == "ignorado"

    c = pedir(p)                                   # una orden nueva del manager sí vale
    assert entradas(p)[-1] == (c, "en_cocina")


def test_borrar_la_que_esta_sonando_la_corta(p, reloj):
    en_vivo(p, reloj)
    cid = pedir(p)
    entregar(p, cid)
    pasar_gracia(p, reloj)
    m = Mundo(p, reloj)
    original = m.escena.canto_estado
    pedida = []

    def estado(clave):
        if not pedida:
            pedida.append(clave)
            assert comando(p, "borrar_cancion", titulo="Duele el amor")["estado"] == "hecho"
        return original(clave)

    m.escena.canto_estado = estado
    m.vaciar()
    assert pedida and tareas(p) == ["interrumpida"] and m.escena.canto_limpio()


def test_borrada_mientras_se_cocinaba_no_resucita(nucleo, p, reloj):
    en_vivo(p, reloj)
    cid = pedir(p)
    t = nucleo.anfitrion.cocina_tomar("pc")
    comando(p, "borrar_cancion", titulo="Duele el amor")
    nucleo.cocina_resultado(t["id"], "pc", ok=True, archivo_ref="canciones/x.mp3", sha256="a" * 64,
                           duracion_ms=3 * MINUTO)
    assert entradas(p) == [(cid, "descartada")] and tareas(p) == []


def test_borrada_antes_de_cocinarse_ya_no_se_cocina(nucleo, p, reloj):
    pedir(p)
    comando(p, "borrar_cancion", titulo="Duele el amor")
    assert nucleo.anfitrion.cocina_tomar("pc") is None


def test_borrar_una_que_no_tenia_la_bloquea_para_el_chat(nucleo, p, reloj):
    """«Llamado de emergencia»: se habían borrado sus filas a mano y el chat la podía volver a generar."""
    en_vivo(p, reloj)
    for _ in range(2):
        r = comando(p, "borrar_cancion", titulo="Llamado de emergencia")
        assert r["estado"] == "hecho" and r["resultado"]["borradas"] == []
        assert r["resultado"]["detalle"] == "no la tenía en el repertorio: queda bloqueada para el chat"
    assert [e for _, e in entradas(p)] == ["descartada"], "una sola marca, aunque se repita la orden"

    pedido = chat(p, "ana", "quiero que cantes llamado de emergencia de daddy yankee")
    assert estados_de_pedidos(p) == [] and nucleo.anfitrion.cocina_tomar("pc") is None
    assert p.db.valor("SELECT estado_atencion FROM interacciones WHERE id = ?",
                      (pedido["interaccion_id"],)) == "ignorado"

    cid = pedir(p, titulo="Llamado de emergencia", artista=None)     # si el manager la pide, sí
    assert entradas(p)[-1] == (cid, "en_cocina")


@pytest.mark.parametrize("orden", ["waka waka", "Waka Waka (Esto es África)"])
def test_borrar_no_se_fija_en_lo_que_va_entre_parentesis(p, reloj, orden):
    en_vivo(p, reloj)
    a = pedir(p, titulo="Waka Waka (Esto es África)", artista="Shakira")
    entregar(p, a)
    r = comando(p, "borrar_cancion", titulo=orden)
    assert r["resultado"]["detalle"] == "borrada: el chat ya no la puede pedir" and entradas(p) == [(a, "descartada")]
    for n, texto in enumerate(("cántame waka waka", "quiero que cantes Waka Waka [video oficial]")):
        chat(p, f"fan{n}", texto)
    assert entradas(p) == [(a, "descartada")]


def test_una_version_descartada_por_repetida_no_veta_la_cancion(p, reloj):
    en_vivo(p, reloj)
    vieja = pedir(p, url=LINK)
    entregar(p, vieja)
    nueva = pedir(p, url=OTRO)
    entregar(p, nueva)
    assert entradas(p) == [(vieja, "descartada"), (nueva, "lista")]
    chat(p, "ana", "quiero que cantes Duele el amor (en vivo)")
    assert [e for _, e in entradas(p)] == ["descartada", "lista", "en_cocina"]


@pytest.mark.parametrize("texto", ["cántame antes de ti", "quiero que cantes Antes de ti de Mon Laferte porfa"])
def test_el_chat_reconoce_una_cancion_con_de_en_el_titulo(nucleo, p, reloj, texto):
    cid = pedir(p, titulo="Antes de ti", artista="Mon Laferte")      # cocinada antes de abrir el stream
    entregar(p, cid)
    p.db.ejecutar("UPDATE pedidos_cancion SET estado = 'cantada'")
    en_vivo(p, reloj)
    chat(p, "ana", texto)
    assert entradas(p) == [(cid, "lista")] and tareas(p) == ["pendiente"]
    assert nucleo.anfitrion.db.valor("SELECT COUNT(*) FROM trabajos_cocina") == 1
