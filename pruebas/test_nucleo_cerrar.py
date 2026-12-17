"""Cerrar un Núcleo cierra todas sus bases (en Windows una base abierta no deja borrar su carpeta)."""
import sqlite3

import pytest


def test_cerrar_cierra_las_bases_del_anfitrion_y_las_de_cada_personaje(nucleo, p):
    assert p.db.valor("SELECT 1") == 1 and nucleo.anfitrion.db.valor("SELECT 1") == 1
    nucleo.cerrar()
    with pytest.raises(sqlite3.ProgrammingError):
        p.db.valor("SELECT 1")
    with pytest.raises(sqlite3.ProgrammingError):
        nucleo.anfitrion.db.valor("SELECT 1")
