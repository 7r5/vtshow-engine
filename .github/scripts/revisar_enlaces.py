"""Revisa que los enlaces relativos de los .md del repo apunten a archivos que existen (sin red).

Los enlaces a internet y a anclas de la misma página (#algo) no se miran; los bloques de código tampoco.
Sale con 1 y lista cada enlace roto si encuentra alguno.
"""
import re
import subprocess
import sys
from pathlib import Path

RAIZ = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
ENLACE = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
BLOQUE = re.compile(r"```.*?```", re.S)

archivos = subprocess.run(["git", "ls-files", "*.md"], cwd=RAIZ, capture_output=True, text=True, check=True).stdout.split()
rotos = []
for nombre in archivos:
    texto = BLOQUE.sub("", (RAIZ / nombre).read_text(encoding="utf-8"))
    for destino in ENLACE.findall(texto):
        if re.match(r"[a-z][a-z0-9+.-]*:", destino, re.I) or destino.startswith("#"):
            continue
        if not (RAIZ / nombre).parent.joinpath(destino.split("#")[0].split("?")[0]).exists():
            rotos.append(f"{nombre}: {destino}")

print("\n".join(rotos) or f"{len(archivos)} archivos .md, enlaces relativos: ok")
sys.exit(1 if rotos else 0)
