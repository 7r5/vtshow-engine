"""`vtshow boca`: medir la calibración de la boca de una canción ya cocinada (issue #20).

    vtshow boca calibrar --guia <voz-guia.wav> --mezcla <cancion.mp3>

Imprime lo que se puede medir sin oído: el desfase entre la guía y la mezcla decodificada (el piso
de `boca_adelanto_ms`) y la tabla de umbrales simulada sobre la envolvente real de esa canción.
El valor final lo decide el manager escuchando; esto le deja los candidatos con números.
"""
from __future__ import annotations

from pathlib import Path

from .calibracion import CalibracionInvalida, calibrar_cancion


def cmd_boca_calibrar(args) -> int:
    try:
        informe = calibrar_cancion(Path(args.guia), Path(args.mezcla),
                                     suavizado_ms=args.suavizado_ms)
    except CalibracionInvalida as e:
        print(f"✗ no se pudo medir: {e}")
        return 1
    print(informe.texto())
    return 0


def registrar(sub) -> None:
    boca = sub.add_parser("boca", help="la boca del avatar: medir su calibración").add_subparsers(
        dest="sub", required=True)
    s = boca.add_parser("calibrar", help="mide el desfase guía↔mezcla y compara umbrales en una canción")
    s.add_argument("--guia", required=True, help="la voz guía WAV que midió la cocina")
    s.add_argument("--mezcla", required=True, help="la mezcla de la canción (MP3)")
    s.add_argument("--suavizado-ms", type=int, default=60,
                   help="el suavizado de la boca del paquete (avatar.yaml, 60 por defecto)")
    s.set_defaults(f=cmd_boca_calibrar)
