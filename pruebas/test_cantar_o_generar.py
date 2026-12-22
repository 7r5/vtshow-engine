"""#177: al pedir una canción el sistema dice si la canta o la genera, y «tocar_cancion» nunca genera."""
import pytest

from conftest import en_vivo
from test_catalogo_sin_duplicados import OTRO, comando, entradas, entregar, estados_de_pedidos, tareas, vaciar


def pedir(p, titulo="Duele el amor", **args) -> dict:
    r = comando(p, "pedir_cancion", titulo=titulo, artista="Alguien", **args)
    assert r["estado"] == "hecho", r
    return r["resultado"]


def cocina(nucleo) -> int:
    return nucleo.anfitrion.db.valor("SELECT COUNT(*) FROM trabajos_cocina")


def lista(p, reloj, titulo="Duele el amor") -> int:
    cid = pedir(p, titulo)["cancion_id"]
    entregar(p, cid)
    vaciar(p, reloj)
    return cid


def test_la_respuesta_dice_si_la_genera_o_la_canta(nucleo, p, reloj):
    en_vivo(p, reloj)
    a = pedir(p)
    assert (a["camino"], a["detalle"]) == ("generar", "no la tengo lista: la voy a generar")
    b = pedir(p)
    assert (b["camino"], b["detalle"]) == ("ya_se_genera", "ya se está generando: la canto cuando esté lista")
    assert b["cancion_id"] == a["cancion_id"] and b["pedido_id"] != a["pedido_id"] and cocina(nucleo) == 1
    entregar(p, a["cancion_id"])
    vaciar(p, reloj)
    c = pedir(p)
    assert (c["camino"], c["detalle"]) == ("cantar", "ya la tengo: la canto")
    assert cocina(nucleo) == 1 and tareas(p) == ["hecha", "pendiente"]


def test_sin_stream_o_al_cierre_la_respuesta_no_promete_que_ya_suena(p, reloj):
    cid = pedir(p)["cancion_id"]
    entregar(p, cid)
    assert pedir(p)["detalle"] == "ya la tengo: la canto cuando abra el stream"
    assert pedir(p, cuando="al_cierre")["detalle"] == "ya la tengo: la canto al cierre"
    assert tareas(p) == []


def test_la_que_fallo_y_la_de_otro_link_se_generan(p, reloj):
    cid = pedir(p)["cancion_id"]
    p.db.ejecutar("UPDATE canciones SET estado = 'fallida' WHERE id = ?", (cid,))
    assert pedir(p)["camino"] == "generar"
    entregar(p, cid)
    assert pedir(p, url=OTRO)["camino"] == "generar"


@pytest.mark.parametrize("cual", ["titulo", "cancion_id"])
def test_tocar_canta_una_lista_sin_pasar_por_la_cocina(nucleo, p, reloj, cual):
    en_vivo(p, reloj)
    cid = lista(p, reloj)
    args = {"titulo": "DUELE EL AMOR"} if cual == "titulo" else {"cancion_id": cid}
    r = comando(p, "tocar_cancion", cuando="ya", **args)
    assert r["estado"] == "hecho" and r["resultado"]["camino"] == "cantar" and r["resultado"]["cancion_id"] == cid
    assert cocina(nucleo) == 1 and tareas(p) == ["hecha", "pendiente"]
    assert p.db.valor("SELECT prioridad FROM tareas WHERE estado = 'pendiente' AND tipo = 'cancion'") == 2
    vaciar(p, reloj)
    assert tareas(p) == ["hecha", "hecha"]


@pytest.mark.parametrize("estado, por_que", [("en_cocina", "todavía se está generando"),
                                             ("espera_link", "no la encontré y espero el link"),
                                             ("fallida", "falló al generarse")])
def test_tocar_una_que_no_esta_lista_lo_dice_y_no_la_genera(nucleo, p, reloj, estado, por_que):
    en_vivo(p, reloj)
    cid = pedir(p)["cancion_id"]
    p.db.ejecutar("UPDATE canciones SET estado = ? WHERE id = ?", (estado, cid))
    antes = (entradas(p), estados_de_pedidos(p), cocina(nucleo))
    r = comando(p, "tocar_cancion", titulo="Duele el amor")
    assert r["estado"] == "rechazado" and r["resultado"]["codigo"] == "cancion_no_lista"
    assert r["resultado"]["detalle"] == f"«Duele el amor» no está lista: {por_que}"
    assert (entradas(p), estados_de_pedidos(p), cocina(nucleo)) == antes and tareas(p) == []


def test_tocar_una_que_no_hay_o_que_se_borro_no_crea_nada(nucleo, p, reloj):
    en_vivo(p, reloj)
    r = comando(p, "tocar_cancion", titulo="Ninguna")
    assert r["resultado"]["codigo"] == "cancion_desconocida" and entradas(p) == [] and cocina(nucleo) == 0
    cid = lista(p, reloj)
    comando(p, "borrar_cancion", titulo="Duele el amor")
    for args in ({"titulo": "Duele el amor"}, {"cancion_id": cid}):
        r = comando(p, "tocar_cancion", **args)
        assert r["estado"] == "rechazado" and r["resultado"]["codigo"] == "cancion_desconocida"
    assert entradas(p) == [(cid, "descartada")] and tareas(p) == ["hecha"]


def test_tocar_con_un_cuando_que_no_existe_no_anota_nada(p, reloj):
    en_vivo(p, reloj)
    lista(p, reloj)
    antes = estados_de_pedidos(p)
    r = comando(p, "tocar_cancion", titulo="Duele el amor", cuando="luego")
    assert r["estado"] == "fallido" and r["resultado"]["codigo"] == "cuando_invalido"
    assert estados_de_pedidos(p) == antes


def test_tocar_prefiere_la_lista_aunque_haya_una_version_cocinandose(p, reloj):
    en_vivo(p, reloj)
    vieja = lista(p, reloj)
    nueva = pedir(p, url=OTRO)["cancion_id"]
    r = comando(p, "tocar_cancion", titulo="Duele el amor")
    assert nueva != vieja and r["resultado"]["cancion_id"] == vieja
