"""Cuenta los descriptores del renderer de Chromium dos veces y falla si crecen (issue #116).

    docker compose ... exec -T pod python - [--segundos 45] [--limite 40] < despliegue/pod/ci_descriptores.py

Corre DENTRO del pod (solo biblioteca estándar, por eso se manda por la entrada estándar). Con `Cache-Control: no-store`
el Chromium de la imagen dejaba una memoria compartida de 2 MiB abierta por cada petición de la página (unas 8 por
segundo con los dos reportes de 250 ms): en 45 s son ~360. Se compara el MISMO proceso al principio y al final
(el renderer que más descriptores tiene es el de la página): un renderer auxiliar que nace o muere en medio no cuenta
ni tapa la fuga, y si el de la página desaparece (se cayó o se reinició) también es una falla.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path


def leer(proc: str = "/proc") -> dict[int, tuple[int, int]]:
    """{pid del renderer: (descriptores abiertos, de ellos memoria compartida `memfd`)}."""
    salida: dict[int, tuple[int, int]] = {}
    for d in Path(proc).iterdir():
        if not d.name.isdigit():
            continue
        try:
            # La línea de comandos de un renderer sale del zygote: queda como una sola cadena con espacios (ver pod/medir.py).
            if b"--type=renderer" not in (d / "cmdline").read_bytes().replace(b"\0", b" ").split():
                continue
            total = memfd = 0
            for fd in os.listdir(d / "fd"):
                try:
                    destino = os.readlink(d / "fd" / fd)
                except OSError:
                    continue
                total += 1
                memfd += destino.startswith("/memfd")
            salida[int(d.name)] = (total, memfd)
        except OSError:
            continue
    return salida


def evaluar(antes: dict[int, tuple[int, int]], despues: dict[int, tuple[int, int]], limite: int) -> list[str]:
    """Los problemas (lista vacía = bien). El renderer de la página es el que más descriptores tenía al principio."""
    if not antes:
        return ["no se vio ningún renderer de Chromium: no hay nada que contar"]
    pid = max(antes, key=lambda p: antes[p][0])
    if pid not in despues:
        return [f"el renderer de la página (pid {pid}) ya no existe: se cayó o se reinició durante la cuenta"]
    crecio = despues[pid][0] - antes[pid][0]
    if crecio > limite:
        return [f"el renderer (pid {pid}) pasó de {antes[pid][0]} a {despues[pid][0]} descriptores "
                f"(+{crecio}, tope {limite}); {despues[pid][1] - antes[pid][1]} de ellos son memoria compartida (memfd)"]
    return []


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--segundos", type=float, default=45)
    ap.add_argument("--limite", type=int, default=40)
    args = ap.parse_args(argv)
    antes = leer()
    time.sleep(args.segundos)
    despues = leer()
    pid = max(antes, key=lambda p: antes[p][0]) if antes else None
    if pid is not None and pid in despues:
        print(f"renderer {pid}: {antes[pid][0]} -> {despues[pid][0]} descriptores en {args.segundos:g} s "
              f"(memfd {antes[pid][1]} -> {despues[pid][1]})")
    problemas = evaluar(antes, despues, args.limite)
    for p in problemas:
        print(f"::error::{p}")
    return 1 if problemas else 0


if __name__ == "__main__":
    sys.exit(main())
