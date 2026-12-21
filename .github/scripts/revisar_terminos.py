"""Revisa que ningún archivo rastreado traiga un término prohibido (#124).

La lista de términos (el nombre del manager, el del personaje, el del canal y las rutas personales) NUNCA
vive en el árbol: llega por la variable de entorno VTSHOW_TERMINOS_PROHIBIDOS, que en el CI se llena desde
el secreto TERMINOS_PROHIBIDOS del repositorio. Los términos van uno por línea (o separados por comas).

Sin lista configurada no hay nada que revisar: sale con 0 y lo dice, para que correrlo en local o en un
fork sin el secreto no bloquee a nadie; la prevención real es el paso del CI, donde el secreto sí existe.
Cuando encuentra un término, reporta solo el archivo y la línea: el término encontrado nunca se imprime,
porque imprimirlo en el log del CI lo republicaría.
"""
import os
import subprocess
import sys
from pathlib import Path

RAIZ = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
BINARIOS = {".png", ".pngRemix", ".mp3", ".wav", ".db", ".jpg", ".ico", ".woff", ".woff2", ".ttf"}


def terminos() -> list[str]:
    crudo = os.environ.get("VTSHOW_TERMINOS_PROHIBIDOS", "")
    return [t.strip() for t in crudo.replace(",", "\n").splitlines() if t.strip()]


def archivos_rastreados(raiz: Path) -> list[str]:
    salida = subprocess.run(["git", "ls-files"], cwd=raiz, capture_output=True, text=True).stdout.split("\n")
    rastreados = [n for n in salida if n]
    if rastreados:
        return rastreados
    return [str(a.relative_to(raiz)).replace("\\", "/") for a in raiz.rglob("*") if a.is_file()
            and not {".git", "__pycache__", ".pytest_cache"} & set(a.parts)]


def revisar(raiz: Path, lista: list[str]) -> list[str]:
    """Una línea por hallazgo: archivo y número de línea, nunca el término."""
    buscados = [t.lower() for t in lista]
    hallazgos = []
    for nombre in archivos_rastreados(raiz):
        ruta = raiz / nombre
        if ruta.suffix in BINARIOS or not ruta.is_file():
            continue
        for numero, linea in enumerate(ruta.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            if any(t in linea.lower() for t in buscados):
                hallazgos.append(f"{nombre}:{numero}: trae un término prohibido")
    return hallazgos


if __name__ == "__main__":
    lista = terminos()
    if not lista:
        print("sin lista de términos configurada (secreto TERMINOS_PROHIBIDOS): revisión omitida")
        sys.exit(0)
    hallazgos = revisar(RAIZ, lista)
    print("\n".join(hallazgos) or "ningún archivo rastreado trae un término prohibido")
    sys.exit(1 if hallazgos else 0)
