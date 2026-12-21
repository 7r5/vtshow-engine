"""Lanza un programa con las páginas enormes transparentes (THP) apagadas (issue #15).

`python -m vtshow.pod.sin_thp -- <programa> <argumentos…>` pide al kernel `PR_SET_THP_DISABLE`
para este proceso y luego se reemplaza por el programa con `execvp`: mismo pid, mismas señales y la
misma salida, así que el supervisor del pod no nota la diferencia. El kernel conserva la marca a
través de `execve` y la hereda a los hijos, así que vale para todo FFmpeg (y x264 dentro de él).

Por qué: con THP, el kernel junta poco a poco en páginas de 2 MB los búferes grandes de x264 y su
memoria residente da un escalón único de ~+135 MB hacia la hora de vida (ver docs/decisiones.md,
«Pod de stream»). Con la marca puesta, ni el modo `always` ni `madvise(MADV_HUGEPAGE)` le dan páginas
enormes a este proceso.

Si el kernel no deja poner la marca (otro sistema, un kernel viejo o un seccomp que lo niega), se
avisa por stderr y el programa arranca igual: perder la transmisión por esto sería peor que el escalón.
"""
from __future__ import annotations

import ctypes
import functools
import os
import sys

PR_SET_THP_DISABLE = 41
PR_GET_THP_DISABLE = 42


@functools.lru_cache(maxsize=1)
def _prctl():
    """`prctl` de la libc que ya está cargada en el proceso (sin buscarla en disco ni lanzar nada)."""
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        f = libc.prctl
    except (OSError, AttributeError, TypeError) as e:
        raise OSError(f"no hay prctl en este sistema: {e}") from e
    f.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    f.restype = ctypes.c_int
    return f


def apagar_thp() -> None:
    """Pone `PR_SET_THP_DISABLE` en este proceso. Levanta OSError si el kernel no lo deja."""
    prctl = _prctl()
    if prctl(PR_SET_THP_DISABLE, 1, 0, 0, 0) != 0:
        e = ctypes.get_errno()
        raise OSError(e, os.strerror(e))


def thp_apagado() -> bool:
    """True si este proceso ya tiene la marca puesta (`PR_GET_THP_DISABLE`)."""
    return _prctl()(PR_GET_THP_DISABLE, 0, 0, 0, 0) == 1


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["--"]:
        args = args[1:]
    if not args:
        print("uso: python -m vtshow.pod.sin_thp -- <programa> [argumentos…]", file=sys.stderr)
        return 2
    try:
        apagar_thp()
    except OSError as e:
        print(f"sin_thp: no se pudieron apagar las páginas enormes ({e}); {args[0]} arranca con ellas", file=sys.stderr)
    sys.stderr.flush()
    try:
        os.execvp(args[0], args)
    except OSError as e:
        print(f"sin_thp: no se pudo ejecutar «{args[0]}»: {e}", file=sys.stderr)
        return 127
    return 0  # no se llega: execvp no vuelve


if __name__ == "__main__":
    sys.exit(main())
