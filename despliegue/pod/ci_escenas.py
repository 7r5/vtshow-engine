"""Ayudas del CI de la imagen para las escenas y el avatar de un personaje dentro del pod (hito 3).

    python despliegue/pod/ci_escenas.py mundo <carpeta>      personajes/ y datos/ de mentiras (Pixela: escenas y avatar)
    python despliegue/pod/ci_escenas.py estado <json>        lo que la página del show dijo de sí misma (GET /v1/estado)
    python despliegue/pod/ci_escenas.py captura <jpg> [--escena CANTO]
                                                             que la captura del stream sea esa escena de ese mundo (por defecto EN VIVO)

Usan los mismos ayudantes que las pruebas (`pruebas/escenas_mundo.py`), así que el CI y `pytest` miran lo mismo.
Nada del arte de verdad entra aquí: es todo generado.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(RAIZ / "pruebas"))


def mundo(carpeta: Path) -> int:
    from escenas_mundo import mundo_del_pod, poner_cancion_de_mentira, webm_con_ffmpeg
    carpeta.mkdir(parents=True, exist_ok=True)
    m = mundo_del_pod(carpeta, webm=webm_con_ffmpeg(carpeta / "video.webm"))
    poner_cancion_de_mentira(m)    # el montaje de las canciones (VTSHOW_CANCIONES_HOST) necesita que la carpeta exista
    print(f"personajes en {m.personajes}\narte en {m.datos / 'arte'}\ncanciones en {m.datos / 'personajes' / 'pixela' / 'canciones'}")
    return 0


def estado(ruta: Path) -> int:
    from escenas_mundo import problemas_del_estado_de_la_pagina
    foto = json.loads(ruta.read_text("utf-8"))
    problemas = []
    if foto.get("edad_ms") is None or foto["edad_ms"] > 3000:
        problemas.append("la página no está reportando")
    problemas += problemas_del_estado_de_la_pagina(foto.get("estado") or {})
    return _resultado(problemas, "la página del show dice que está en EN VIVO, con el avatar y la música, sin errores")


def captura(ruta: Path, escena: str) -> int:
    from escenas_mundo import pixeles, problemas_de_la_escena
    from vtshow.pod.medir import esquinas_con_navegador
    problemas = problemas_de_la_escena(pixeles(ruta), escena)
    sucias = esquinas_con_navegador(ruta)
    if sucias:
        problemas.append(f"algo claro en {', '.join(sucias)} (¿una burbuja del navegador?)")
    return _resultado(problemas, f"el stream muestra la escena {escena} de ese mundo")


def _resultado(problemas: list[str], bien: str) -> int:
    for p in problemas:
        print(f"::error::{p}")
    print(bien if not problemas else f"{len(problemas)} problema(s)")
    return 1 if problemas else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("que", choices=["mundo", "estado", "captura"])
    ap.add_argument("ruta", type=Path)
    ap.add_argument("--escena", default="EN VIVO", help="solo con «captura»")
    args = ap.parse_args()
    if args.que == "captura":
        return captura(args.ruta, args.escena)
    return {"mundo": mundo, "estado": estado}[args.que](args.ruta)


if __name__ == "__main__":
    sys.exit(main())
