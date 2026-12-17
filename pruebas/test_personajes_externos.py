"""Los personajes reales viven fuera del repo: el motor los carga de VTSHOW_PERSONAJES (o --personajes)."""
import shutil
from pathlib import Path

import pytest

from vtshow.cli import main
from vtshow.nucleo.app import Nucleo
from conftest import RAIZ


@pytest.fixture
def externo(tmp_path) -> Path:
    """Una carpeta de paquetes fuera del repo, con un solo personaje que el repo no trae."""
    carpeta = tmp_path / "otro-repo" / "personajes"
    destino = carpeta / "otra"
    shutil.copytree(RAIZ / "personajes" / "pixela", destino)
    ruta = destino / "personaje.yaml"
    ruta.write_text(ruta.read_text(encoding="utf-8").replace("slug: pixela", "slug: otra")
                    .replace("nombre_publico: Pixela", "nombre_publico: Otra"), encoding="utf-8")
    return carpeta


def test_el_motor_carga_los_personajes_de_la_ruta_externa_y_no_los_del_repo(externo, tmp_path, monkeypatch, reloj):
    datos = tmp_path / "datos"
    monkeypatch.setenv("VTSHOW_PERSONAJES", str(externo))
    monkeypatch.setenv("VTSHOW_DATOS", str(datos))
    assert main(["validar", str(externo / "otra")]) == 0
    assert main(["personaje", "alta", "otra"]) == 0
    n = Nucleo(datos=datos, personajes_dir=externo, reloj=reloj)
    assert sorted(n.personajes) == ["otra"]
    assert (RAIZ / "personajes" / "pixela").is_dir() and "pixela" not in n.personajes


def test_la_opcion_personajes_gana_a_la_variable_de_entorno(externo, tmp_path, monkeypatch):
    monkeypatch.setenv("VTSHOW_PERSONAJES", str(tmp_path / "no-existe"))
    monkeypatch.setenv("VTSHOW_DATOS", str(tmp_path / "datos"))
    assert main(["--personajes", str(externo), "personaje", "alta", "otra"]) == 0


def test_el_repo_no_trae_personajes_reales():
    """Solo la plantilla y el personaje de ejemplo: los reales van en su propio repo privado."""
    carpetas = sorted(p.name for p in (RAIZ / "personajes").iterdir() if p.is_dir())
    assert carpetas == ["_plantilla", "pixela"]
