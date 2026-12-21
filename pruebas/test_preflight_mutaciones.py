"""Cada chequeo nuevo del preflight (#28) se rompe a propósito para ver que su prueba lo nota.

La verificación corre el preflight de verdad contra un Núcleo nuevo: con el chequeo sano el
turno se aborta, y con el chequeo anulado el mismo pod malo abre en «espera» — si eso no pasa,
el chequeo no estaba cuidando nada.
"""
import pytest

from vtshow.nucleo import programador
from vtshow.reloj import RelojFalso

from conftest import nuevo_nucleo
import test_programador_y_cocina as t

pytestmark = pytest.mark.mutacion


def _corre(tmp_path, personajes_dir, nombre, reporte, chequeo_roto=None):
    reloj = RelojFalso()
    n = nuevo_nucleo(tmp_path / nombre, personajes_dir, reloj)
    n.alta_personaje("pixela")
    p = n.personaje("pixela")
    if chequeo_roto is not None:
        n.programador.chequeos = [lambda p_, c=c: None if c is chequeo_roto else c(p_)
                                  for c in n.programador.chequeos]
    tid = t._preflight_con_pod(n, p, reloj, reporte)
    t._abortada_con(n, p, tid)
    n.cerrar()


def detecta(tmp_path, personajes_dir, nombre, reporte, chequeo):
    _corre(tmp_path, personajes_dir, f"{nombre}-sano", reporte)
    with pytest.raises(AssertionError):
        _corre(tmp_path, personajes_dir, f"{nombre}-roto", reporte, chequeo)


def test_sin_chequeo_de_reporte_un_pod_caido_abre(tmp_path, personajes_dir):
    detecta(tmp_path, personajes_dir, "reporte", None, programador.chequeo_pod_reporta)


def test_sin_chequeo_de_pagina_una_pagina_muda_abre(tmp_path, personajes_dir):
    detecta(tmp_path, personajes_dir, "pagina", {**t.POD_SANO, "pagina_ms": 9000},
            programador.chequeo_pod_pagina)


def test_sin_chequeo_de_escena_la_equivocada_abre(tmp_path, personajes_dir):
    detecta(tmp_path, personajes_dir, "escena", {**t.POD_SANO, "escena": "EN VIVO"},
            programador.chequeo_pod_escena_inicial)


def test_sin_chequeo_de_audio_el_silencio_abre(tmp_path, personajes_dir):
    detecta(tmp_path, personajes_dir, "audio", {**t.POD_SANO, "audio_db": -120.0},
            programador.chequeo_pod_audio)


def test_sin_chequeo_de_salida_sin_mediamtx_abre(tmp_path, personajes_dir):
    detecta(tmp_path, personajes_dir, "salida", {**t.POD_SANO, "mediamtx": False},
            programador.chequeo_pod_salida)
