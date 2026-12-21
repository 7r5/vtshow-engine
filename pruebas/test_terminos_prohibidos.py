"""El paso de CI que impide que un nombre real vuelva al árbol (#124).

La lista de términos vive en un secreto del repositorio, nunca en el árbol: el script
`.github/scripts/revisar_terminos.py` la lee de la variable VTSHOW_TERMINOS_PROHIBIDOS.
El término de prueba de este archivo es inventado y se arma por partes, igual que las
muestras de patrones_secretos.py, para que ninguna prueba se encuentre a sí misma.
"""
import os
import subprocess
import sys
from pathlib import Path

from conftest import RAIZ

SCRIPT = RAIZ / ".github" / "scripts" / "revisar_terminos.py"
TERMINO = "Zz" + "termino" + "inventado" + "Zz"     # no es ningún nombre real


def _repo(tmp_path: Path, archivos: dict[str, str], rastrear: bool = True) -> Path:
    for nombre, texto in archivos.items():
        ruta = tmp_path / nombre
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_text(texto, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    if rastrear:
        subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    return tmp_path


def _correr(raiz: Path, terminos: str | None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    if terminos is None:
        env.pop("VTSHOW_TERMINOS_PROHIBIDOS", None)
    else:
        env["VTSHOW_TERMINOS_PROHIBIDOS"] = terminos
    return subprocess.run([sys.executable, str(SCRIPT), str(raiz)],
                          capture_output=True, text=True, env=env)


def test_un_termino_puesto_a_proposito_en_un_archivo_rastreado_hace_fallar(tmp_path):
    """La rotura a propósito del #124: el término de prueba en el árbol rompe el paso."""
    raiz = _repo(tmp_path, {"docs/nota.md": f"# Nota\n\nesto menciona a {TERMINO} en prosa\n"})
    r = _correr(raiz, TERMINO)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "docs/nota.md:3" in r.stdout


def test_el_reporte_nunca_imprime_el_termino_encontrado(tmp_path):
    raiz = _repo(tmp_path, {"a.txt": f"{TERMINO}\n"})
    r = _correr(raiz, TERMINO)
    assert r.returncode == 1
    assert TERMINO not in r.stdout + r.stderr


def test_sin_terminos_en_el_arbol_pasa(tmp_path):
    raiz = _repo(tmp_path, {"docs/nota.md": "# Nota\n\nsolo texto limpio\n", "codigo.py": "x = 1\n"})
    r = _correr(raiz, TERMINO)
    assert r.returncode == 0, r.stdout + r.stderr


def test_la_busqueda_no_distingue_mayusculas(tmp_path):
    raiz = _repo(tmp_path, {"a.txt": f"en minúsculas: {TERMINO.lower()}\n"})
    r = _correr(raiz, TERMINO)
    assert r.returncode == 1, r.stdout + r.stderr


def test_un_archivo_no_rastreado_no_cuenta(tmp_path):
    raiz = _repo(tmp_path, {"limpio.txt": "nada\n"})
    (tmp_path / "borrador.txt").write_text(f"{TERMINO}\n", encoding="utf-8")   # sin git add
    r = _correr(raiz, TERMINO)
    assert r.returncode == 0, r.stdout + r.stderr


def test_sin_lista_configurada_no_bloquea_y_lo_dice(tmp_path):
    raiz = _repo(tmp_path, {"a.txt": f"{TERMINO}\n"})
    r = _correr(raiz, None)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "omitida" in r.stdout


def test_varios_terminos_separados_por_lineas_o_comas(tmp_path):
    otro = "Qq" + "otro" + "inventado" + "Qq"
    raiz = _repo(tmp_path, {"a.txt": f"{otro}\n"})
    r = _correr(raiz, f"{TERMINO},{otro}\n")
    assert r.returncode == 1, r.stdout + r.stderr


def test_el_arbol_real_no_trae_los_terminos_del_entorno():
    """En el CI, donde el secreto sí está, esta misma prueba barre el árbol de verdad."""
    if not os.environ.get("VTSHOW_TERMINOS_PROHIBIDOS"):
        return
    r = _correr(RAIZ, os.environ["VTSHOW_TERMINOS_PROHIBIDOS"])
    assert r.returncode == 0, r.stdout
