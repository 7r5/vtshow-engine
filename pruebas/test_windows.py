"""Lo que salió al probar vtshow en la PC de Windows (2026-12-16).

1. La consola cp1252 reventaba al imprimir ✓/✗ si nadie ponía PYTHONUTF8=1 a mano.
2. `simular` y `cocina probar` terminaban con WinError 32: la carpeta temporal no se podía borrar porque las bases del
   Núcleo efímero seguían abiertas (en Windows un archivo abierto no se borra).
"""
import io
import sqlite3
import sys
from pathlib import Path

import pytest

from vtshow import simulacion
from vtshow.cli import _consola_utf8, main
from vtshow.nucleo.app import Nucleo

RAIZ = Path(__file__).resolve().parent.parent


def consola_cp1252():
    crudo = io.BytesIO()
    return crudo, io.TextIOWrapper(crudo, encoding="cp1252")    # así viene la consola de Windows


def test_la_consola_cp1252_no_revienta_con_las_palomitas(monkeypatch):
    crudo, flujo = consola_cp1252()
    crudo_err, flujo_err = consola_cp1252()
    monkeypatch.setattr(sys, "stdout", flujo)
    monkeypatch.setattr(sys, "stderr", flujo_err)
    _consola_utf8()
    print("✓ canción lista")
    print("✗ algo falló", file=sys.stderr)
    flujo.flush()
    flujo_err.flush()
    assert crudo.getvalue().decode("utf-8") == "✓ canción lista\n"
    assert crudo_err.getvalue().decode("utf-8") == "✗ algo falló\n"


def test_un_flujo_que_no_se_puede_reconfigurar_se_deja_como_esta(monkeypatch):
    monkeypatch.setattr(sys, "stdout", io.StringIO())          # no tiene `reconfigure`
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    _consola_utf8()
    print("✓")
    assert sys.stdout.getvalue() == "✓\n"


def test_todo_comando_imprime_sus_palomitas_en_una_consola_cp1252(monkeypatch):
    crudo, flujo = consola_cp1252()
    monkeypatch.setattr(sys, "stdout", flujo)
    monkeypatch.setattr(sys, "stderr", flujo)
    assert main(["validar", str(RAIZ / "personajes" / "pixela")]) == 0
    flujo.flush()
    assert "✓" in crudo.getvalue().decode("utf-8")


def espiar_cierres(monkeypatch):
    """Anota cada Núcleo que se cierra y comprueba, justo después, que sus bases ya no responden."""
    cerrados = []
    original = Nucleo.cerrar

    def cerrar(self):
        original(self)
        with pytest.raises(sqlite3.ProgrammingError):
            self.anfitrion.db.valor("SELECT 1")
        cerrados.append(self)
    monkeypatch.setattr(Nucleo, "cerrar", cerrar)
    return cerrados


def test_simular_cierra_las_bases_antes_de_borrar_su_carpeta(monkeypatch, personajes_dir, capsys):
    cerrados = espiar_cierres(monkeypatch)
    assert main(["--personajes", str(personajes_dir), "simular", "--horas", "2"]) == 0
    assert len(cerrados) == 1
    assert "✓ sin problemas" in capsys.readouterr().out


def test_simular_cierra_las_bases_aunque_la_simulacion_reviente(monkeypatch, personajes_dir):
    cerrados = espiar_cierres(monkeypatch)

    def revienta(self):
        raise RuntimeError("se cayó a la mitad")
    monkeypatch.setattr(simulacion.Simulacion, "correr", revienta)
    with pytest.raises(RuntimeError, match="a la mitad"):
        main(["--personajes", str(personajes_dir), "simular", "--horas", "2"])
    assert len(cerrados) == 1


def test_simular_cierra_las_bases_tambien_cuando_reporta_problemas(monkeypatch, personajes_dir, capsys):
    cerrados = espiar_cierres(monkeypatch)
    original = simulacion.Simulacion.correr

    def con_problema(self):
        r = original(self)
        r.problemas.append("problema inventado")
        return r
    monkeypatch.setattr(simulacion.Simulacion, "correr", con_problema)
    assert main(["--personajes", str(personajes_dir), "simular", "--horas", "2"]) == 1
    assert len(cerrados) == 1 and "✗ problemas" in capsys.readouterr().out
