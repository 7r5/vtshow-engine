"""Las comprobaciones con las que el e2e y el CI de la imagen dicen que la escena de un personaje está de verdad en el stream.
Una comprobación que nunca ha fallado no demuestra nada: aquí se les enseña una escena completa y cada una sin una capa."""
import numpy as np
import pytest

from escenas_mundo import problemas_de_la_escena, problemas_del_estado_de_la_pagina

CAPAS = {
    "el fondo": None,
    "la imagen": ((200, 300, 100, 140), (250, 200, 0)),
    "el video": ((400, 100, 100, 100), (0, 0, 255)),
    "el avatar": ((600, 300, 80, 100), (105, 105, 200)),
    "la página": ((20, 800, 20, 20), (0, 255, 0)),
}


def escena(sin: str | None = None):
    img = np.zeros((720, 1280, 3), dtype=np.uint8)
    img[:] = (20, 20, 40) if sin != "el fondo" else (0, 0, 0)
    for nombre, capa in CAPAS.items():
        if capa and nombre != sin:
            (y, x, alto, ancho), color = capa
            img[y:y + alto, x:x + ancho] = color
    return img


def test_una_escena_completa_no_tiene_problemas():
    assert problemas_de_la_escena(escena()) == []


@pytest.mark.parametrize("falta", list(CAPAS))
def test_cada_capa_que_falta_se_nombra(falta):
    problemas = problemas_de_la_escena(escena(sin=falta))
    assert len(problemas) == 1 and falta in problemas[0], problemas


def test_una_pantalla_negra_no_pasa():
    assert len(problemas_de_la_escena(np.zeros((720, 1280, 3), dtype=np.uint8))) == 5
    assert len(problemas_de_la_escena(np.zeros((720, 1280, 3), dtype=np.uint8), "CANTO")) == 1       # le falta el avatar


def canto(*, con_avatar=True, con_cuadro=False, con_fondo=False):
    img = np.zeros((720, 1280, 3), dtype=np.uint8)
    if con_avatar:
        img[493:573, 373:426] = (105, 105, 200)
    if con_cuadro:
        img[200:300, 467:600] = (250, 200, 0)
    if con_fondo:
        img[:] = (20, 20, 40)
    return img


def test_canto_es_el_avatar_solo_sobre_negro():
    assert problemas_de_la_escena(canto(), "CANTO") == []


@pytest.mark.parametrize("img, texto", [
    (canto(con_avatar=False), "no se ve el avatar"),
    (canto(con_cuadro=True), "se ve la imagen de EN VIVO"),
    (canto(con_fondo=True), "se ve el fondo de EN VIVO"),
])
def test_canto_no_pasa_si_falta_el_avatar_o_sigue_algo_de_en_vivo(img, texto):
    problemas = problemas_de_la_escena(img, "CANTO")
    assert any(texto in p for p in problemas), problemas


def test_en_vivo_completa_no_pasa_por_canto():
    assert problemas_de_la_escena(escena(), "CANTO"), "una EN VIVO que sigue en pantalla no puede dar por buena a CANTO"


BUENO = {"listo": True, "escena": "EN VIVO", "pagina": {"errores": [], "avatar_listo": True}, "fondo": {"sonando": True}}


def estado(**cambios):
    d = {**BUENO, "pagina": dict(BUENO["pagina"]), "fondo": dict(BUENO["fondo"])}
    for clave, valor in cambios.items():
        if clave in ("errores", "avatar_listo"):
            d["pagina"][clave] = valor
        else:
            d[clave] = valor
    return d


def test_una_pagina_sana_no_tiene_problemas():
    assert problemas_del_estado_de_la_pagina(BUENO) == []


@pytest.mark.parametrize("cambio, texto", [
    ({"listo": False}, "no está lista"),
    ({"escena": "CANTO"}, "«CANTO»"),
    ({"errores": ["no arrancó: x"]}, "errores de la página"),
    ({"avatar_listo": False}, "avatar"),
    ({"fondo": {"sonando": False}}, "música"),
    ({"fondo": None}, "música"),
])
def test_cada_cosa_que_la_pagina_no_cumple_se_dice(cambio, texto):
    problemas = problemas_del_estado_de_la_pagina(estado(**cambio))
    assert len(problemas) == 1 and texto in problemas[0], problemas
