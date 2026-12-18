"""Un personaje real dentro de personajes/ nunca entra al repo público: git ni lo ve (#68).

En la PC del manager, el clon del motor puede traer una carpeta personajes/<slug>/ del
personaje real (sin versionar, para cargarlo con VTSHOW_PERSONAJES apuntando al repo
privado o como copia local). Sin esta regla, un `git add .` la metería a un commit de un
repo público. Solo _plantilla/ y pixela/ pertenecen al motor.
"""
import subprocess

import pytest

from conftest import RAIZ


def test_git_ignora_cualquier_personaje_que_no_sea_la_plantilla_o_pixela():
    if not (RAIZ / ".git").exists():
        pytest.skip("sin repositorio")
    rutas = [
        "personajes/otro-personaje/personaje.yaml",
        "personajes/pixela/personaje.yaml",
        "personajes/_plantilla/personaje.yaml",
    ]
    r = subprocess.run(["git", "check-ignore", *rutas], cwd=RAIZ,
                       capture_output=True, text=True)
    assert r.stdout.split() == ["personajes/otro-personaje/personaje.yaml"]
