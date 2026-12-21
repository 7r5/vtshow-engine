"""Qué pruebas fallaron al menos una vez en las N corridas de la suite (workflow nocturno `estabilidad.yml`, #126).

Lee los `rep-*.xml` (junit) de una carpeta y escribe una tabla: cada prueba que falló alguna vez, cuántas veces de
cuántas corridas y el primer mensaje. Sale con 1 si alguna falló (el workflow queda rojo y se nota) y con 0 si las
N corridas pasaron enteras. Si existe GITHUB_STEP_SUMMARY, la tabla también va ahí. No usa nada fuera de la biblioteca estándar.
"""
from __future__ import annotations

import os
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path


def resumir(carpeta: Path) -> tuple[str, bool]:
    archivos = sorted(Path(carpeta).glob("rep-*.xml"))
    if not archivos:
        return "No hay resultados (`rep-*.xml`): las corridas no produjeron nada.", True
    fallos: dict[str, list[tuple[int, str]]] = defaultdict(list)
    corridas_completas = 0
    for n, archivo in enumerate(archivos, 1):
        try:
            raiz = ET.parse(archivo).getroot()
        except ET.ParseError:
            fallos[f"(la corrida {n} no dejó un junit legible: {archivo.name})"].append((n, "el pytest murió antes de escribirlo"))
            continue
        corridas_completas += 1
        for caso in raiz.iter("testcase"):
            malo = caso.find("failure")
            if malo is None:
                malo = caso.find("error")
            if malo is not None:
                nombre = f"{caso.get('classname', '')}::{caso.get('name', '')}".strip(":")
                mensaje = (malo.get("message") or malo.text or "").strip().splitlines()
                fallos[nombre].append((n, (mensaje[0] if mensaje else "")[:200]))
    total = len(archivos)
    lineas = [f"## Estabilidad de la suite: {total} corridas completas sobre `main`", ""]
    if not fallos:
        lineas.append(f"Las {total} corridas pasaron enteras: ninguna prueba falló.")
        return "\n".join(lineas), False
    lineas += [f"**{len(fallos)} prueba(s) fallaron al menos una vez.**", "",
               "| Prueba | Fallos | Primer mensaje |", "|---|---|---|"]
    for nombre, veces in sorted(fallos.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        mensaje = veces[0][1].replace("|", "\\|")
        lineas.append(f"| `{nombre}` | {len(veces)} de {total} (corridas {', '.join(str(n) for n, _ in veces)}) | {mensaje} |")
    return "\n".join(lineas), True


def main(argv: list[str]) -> int:
    carpeta = Path(argv[1]) if len(argv) > 1 else Path("resultados")
    texto, hubo_fallos = resumir(carpeta)
    print(texto)
    destino = os.environ.get("GITHUB_STEP_SUMMARY")
    if destino:
        with open(destino, "a", encoding="utf-8") as f:
            f.write(texto + "\n")
    return 1 if hubo_fallos else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
