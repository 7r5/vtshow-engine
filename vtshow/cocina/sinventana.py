"""Programas lanzados desde la PC sin abrir ventanas.

En Windows, un programa de consola lanzado por un proceso que no tiene consola (una tarea programada, `pythonw`)
abre su propia ventana negra cada vez; con yt-dlp y ffprobe se vería parpadear. `CREATE_NO_WINDOW` les da una consola
sin ventana, y lo que ellos lancen la hereda. Fuera de Windows no hace falta nada."""
from __future__ import annotations

import os

ES_WINDOWS = os.name == "nt"
CREATE_NO_WINDOW = 0x08000000


def sin_ventana(extra: int = 0) -> dict:
    """Argumentos extra para `subprocess.run/Popen`: vacíos fuera de Windows."""
    return {"creationflags": CREATE_NO_WINDOW | extra} if ES_WINDOWS else {}
