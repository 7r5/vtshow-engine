"""Los dos bugs que salieron al probar la cocina en la PC (Windows, 2026-12-16).

1. La consola cp1252 reventaba al imprimir ✓/✗ sin PYTHONUTF8=1 a mano.
2. `cocina probar` terminaba RC=1 con WinError 32: la carpeta temporal no se
   podía borrar porque las bases del Núcleo efímero seguían abiertas, y el
   resumen nunca se imprimía aunque la canción hubiera quedado lista.
"""
from __future__ import annotations

import io
import shutil
import sqlite3
import sys

import pytest

from vtshow.cli import _consola_utf8


def test_la_consola_cp1252_no_revienta_con_las_palomitas(monkeypatch):
    crudo = io.BytesIO()
    flujo = io.TextIOWrapper(crudo, encoding="cp1252")   # así viene la consola de Windows
    monkeypatch.setattr(sys, "stdout", flujo)
    monkeypatch.setattr(sys, "stderr", flujo)
    _consola_utf8()
    print("✓ canción lista")
    print("✗ algo falló", file=sys.stderr)
    flujo.flush()
    assert crudo.getvalue().decode("utf-8") == "✓ canción lista\n✗ algo falló\n"


def test_cerrar_el_nucleo_cierra_todas_las_bases(nucleo, datos):
    nucleo.cerrar()
    with pytest.raises(sqlite3.ProgrammingError):
        nucleo.personaje("pixela").db.valor("SELECT 1")
    with pytest.raises(sqlite3.ProgrammingError):
        nucleo.anfitrion.db.valor("SELECT 1")
    nucleo.cerrar()                       # cerrar dos veces no revienta
    shutil.rmtree(datos)                  # y la carpeta ya se puede borrar (en Windows, solo así)
    assert not datos.exists()
