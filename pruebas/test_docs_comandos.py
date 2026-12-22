"""Todo `vtshow …` que la documentación pone en un bloque de código lo entiende la CLI de verdad (#134).

No ejecuta nada: pasa cada línea por el analizador de argumentos de `vtshow`. Una guía que dice `vtshow setup --arreglar` con una
opción que ya no existe, o un subcomando renombrado, se rompe aquí y no el día de la instalación. No reemplaza seguir la guía en la
NAS y la PC (eso lo valida Muse), pero quita de en medio lo que se puede ver sin ellas.
"""
import contextlib
import io
import re
import shlex

import pytest

from vtshow.cli import crear_parser

from conftest import RAIZ

ARCHIVOS = sorted([*(RAIZ / "docs").glob("*.md"), RAIZ / "README.md"])


def comandos():
    """(archivo, línea, comando) de cada línea de un bloque de código que empieza con `vtshow `."""
    for archivo in ARCHIVOS:
        dentro = False
        for n, linea in enumerate(archivo.read_text("utf-8").splitlines(), 1):
            if linea.lstrip().startswith("```"):
                dentro = not dentro
                continue
            texto = linea.strip()
            if dentro and texto.startswith("vtshow ") and "…" not in texto and "..." not in texto:
                yield archivo.name, n, texto


def argv_de(texto: str) -> list[str]:
    texto = re.sub(r"<[^>]+>", "x", texto)               # marcadores <slug>, <carpeta>…
    texto = re.sub(r"\s\[[^\]]*\]", "", texto)            # los opcionales de la sintaxis: [--revisar]
    try:
        return shlex.split(texto, comments=True)
    except ValueError:                                    # la comilla que cierra un `sh -c "…"` de varias líneas
        return shlex.split(texto.rstrip('"'), comments=True)


def entiende(argv: list[str]) -> str | None:
    """None si la CLI lo acepta; si no, lo que dijo argparse."""
    err = io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        try:
            crear_parser().parse_args(argv[1:])
        except SystemExit as e:
            if e.code not in (0, None):
                return err.getvalue().strip().splitlines()[-1]
    return None


def test_hay_comandos_que_revisar():
    assert len(list(comandos())) >= 50, "si la documentación cambió de formato y este barrido no ve nada, pasaría vacío"


@pytest.mark.parametrize("archivo, linea, texto", list(comandos()), ids=lambda v: str(v)[:60])
def test_la_cli_entiende_el_comando_de_la_documentacion(archivo, linea, texto):
    problema = entiende(argv_de(texto))
    assert problema is None, f"{archivo}:{linea}: «{texto}» → {problema}"


def test_el_barrido_si_detecta_una_opcion_que_no_existe_ni_un_subcomando_renombrado():
    assert entiende(argv_de("vtshow setup --arreglar")) is None
    assert entiende(argv_de("vtshow setup --arreglar-todo")) is not None
    assert entiende(argv_de("vtshow instalar-todo")) is not None
    assert entiende(argv_de("vtshow comunidad importar <archivo> --personaje <slug> [--revisar]")) is None
