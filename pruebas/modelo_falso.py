"""Un modelo de PNGTuber Remix falso, escrito con el mismo formato de Godot que el real.

Lo usan las pruebas del extractor (test_arte.py) y las del avatar web (test_avatar_*.py): cada estado
tiene colores sólidos propios, así que una prueba puede leer un pixel del lienzo y saber qué capas se ven.
"""
from __future__ import annotations

import struct
import zlib
from pathlib import Path


def png(ancho: int, alto: int, rgba: tuple[int, int, int, int] = (0, 0, 0, 0)) -> bytes:
    def trozo(tipo: bytes, datos: bytes) -> bytes:
        return struct.pack(">I", len(datos)) + tipo + datos + struct.pack(">I", zlib.crc32(tipo + datos))
    fila = b"\x00" + bytes(rgba) * ancho
    return (b"\x89PNG\r\n\x1a\n" + trozo(b"IHDR", struct.pack(">IIBBBBB", ancho, alto, 8, 6, 0, 0, 0))
            + trozo(b"IDAT", zlib.compress(fila * alto)) + trozo(b"IEND", b""))


def hoja(cuadros: list[tuple[int, int, int, int]], ancho: int, alto: int) -> bytes:
    """Una hoja de sprites: un cuadro de `ancho`×`alto` por color, de izquierda a derecha."""
    def trozo(tipo: bytes, datos: bytes) -> bytes:
        return struct.pack(">I", len(datos)) + tipo + datos + struct.pack(">I", zlib.crc32(tipo + datos))
    fila = b"\x00" + b"".join(bytes(c) * ancho for c in cuadros)
    return (b"\x89PNG\r\n\x1a\n" + trozo(b"IHDR", struct.pack(">IIBBBBB", ancho * len(cuadros), alto, 8, 6, 0, 0, 0))
            + trozo(b"IDAT", zlib.compress(fila * alto)) + trozo(b"IEND", b""))


class V2(tuple):
    pass


class Obj:
    def __init__(self, clase, props):
        self.clase, self.props = clase, props


def var(v) -> bytes:
    """Serializa un valor como Variant de Godot 4 (lo que `var_to_bytes` escribe)."""
    def s(x: str) -> bytes:
        b = x.encode()
        return struct.pack("<I", len(b)) + b + b"\0" * (-len(b) % 4)
    if v is None:
        return struct.pack("<I", 0)
    if isinstance(v, bool):
        return struct.pack("<II", 1, int(v))
    if isinstance(v, int):
        return struct.pack("<Ii", 2, v) if -2**31 <= v < 2**31 else struct.pack("<Iq", 2 | 1 << 16, v)
    if isinstance(v, float):
        return struct.pack("<If", 3, v)
    if isinstance(v, str):
        return struct.pack("<I", 4) + s(v)
    if isinstance(v, V2):
        return struct.pack("<Iff", 5, *v)
    if isinstance(v, bytes):
        return struct.pack("<II", 29, len(v)) + v + b"\0" * (-len(v) % 4)
    if isinstance(v, Obj):
        out = struct.pack("<I", 24) + s(v.clase) + struct.pack("<I", len(v.props))
        for k, x in v.props.items():
            out += s(k) + var(x)
        return out
    if isinstance(v, dict):
        out = struct.pack("<II", 27, len(v))
        for k, x in v.items():
            out += var(k) + var(x)
        return out
    if isinstance(v, list):
        return struct.pack("<II", 28, len(v)) + b"".join(var(x) for x in v)
    raise TypeError(type(v))


def archivo(ruta: Path, proyecto: dict) -> Path:
    cuerpo = var(proyecto)
    ruta.write_bytes(struct.pack("<I", len(cuerpo)) + cuerpo)
    return ruta


# ── un modelo con muchos estados, para el avatar web ──────────────

CON_SOMBRERO = ("charro", "texana", "cumbia", "rockera", "metalera")
BODY, BOCA_CERRADA, BOCA_ABIERTA, SOMBRERO = (200, 300), (60, 30), (60, 60), (120, 60)
CENTROS = {"boca": (0.0, 80.0), "sombrero": (0.0, -150.0), "hoja": (80.0, 0.0)}
COLOR_BOCA_CERRADA, COLOR_BOCA_ABIERTA, COLOR_SOMBRERO = (255, 255, 255, 255), (20, 20, 20, 255), (255, 0, 255, 255)
CUADROS_HOJA = [(255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255), (255, 255, 0, 255)]
ESTADO_CON_HOJA = "bailando"          # su capa animada: 4 cuadros a 2 fps
ESTADO_QUE_SE_MUEVE = "idle"          # su movimiento propio: Wobble en x (10 px a 0.5 Hz) y en y (6 px a 0.25 Hz)


def color_de(indice: int) -> tuple[int, int, int, int]:
    """El color del cuerpo del estado `indice`: todos distintos entre sí y de los de la boca y el sombrero."""
    return (40 + (indice * 37) % 160, 40 + (indice * 91) % 160, 40 + (indice * 53) % 160, 255)


def proyecto(estados: list[str]) -> dict:
    """Un proyecto de Remix con `estados`: cuerpo de color propio, boca cerrada/abierta y, para los de género, sombrero."""
    n = len(estados)

    def st(visible, *, talk=None, pos=(0.0, 0.0), z=0, hframes=1, fps=1.0):
        return {"visible": visible, "should_talk": talk is not None, "open_mouth": talk == "abierta", "position": V2(pos),
                "z_index": z, "hframes": hframes, "animation_speed": fps, "scale": V2((1.0, 1.0)), "rotation": 0.0,
                "offset": V2((0.0, 0.0)), "blend_mode": "Normal"}

    imagenes, sprites, siguiente = [], [], [100]

    def imagen(nombre, datos, sheet=False):
        siguiente[0] += 1
        imagenes.append({"id": siguiente[0], "image_name": nombre, "runtime_texture": datos, "sprite_sheet": sheet})
        return siguiente[0]

    def sprite(nombre, img, por_estado):
        sprites.append({"sprite_name": nombre, "image_id": img, "parent_id": 0.0, "states": por_estado})

    for i, e in enumerate(estados):
        solo = lambda **kw: [st(True, **kw) if j == i else st(False) for j in range(n)]  # noqa: E731
        sprite(f"{e}-cuerpo", imagen(f"{e}-cuerpo", png(*BODY, color_de(i))), solo(z=0))
        sprite(f"{e}-boca-cerrada", imagen(f"{e}-boca-cerrada", png(*BOCA_CERRADA, COLOR_BOCA_CERRADA)),
               solo(talk="cerrada", pos=CENTROS["boca"], z=1))
        sprite(f"{e}-boca-abierta", imagen(f"{e}-boca-abierta", png(*BOCA_ABIERTA, COLOR_BOCA_ABIERTA)),
               solo(talk="abierta", pos=(CENTROS["boca"][0], CENTROS["boca"][1] + 15), z=1))
        if e.split()[0] in CON_SOMBRERO:
            sprite(f"{e}-sombrero-arriba", imagen(f"{e}-sombrero-arriba", png(*SOMBRERO, COLOR_SOMBRERO)),
                   solo(pos=CENTROS["sombrero"], z=2))
        if e == ESTADO_CON_HOJA:
            sprite(f"{e}-animacion", imagen(f"{e} (animacion)", hoja(CUADROS_HOJA, 40, 40), True),
                   solo(pos=CENTROS["hoja"], z=3, hframes=len(CUADROS_HOJA), fps=2.0))

    def ajustes(e):
        quieto = {"xAmp": 0.0, "xFrq": 0.0, "yAmp": 0.0, "yFrq": 0.0}
        mueve = {"xAmp": 10.0, "xFrq": 0.5, "yAmp": 6.0, "yFrq": 0.25}
        p = mueve if e == ESTADO_QUE_SE_MUEVE else quieto
        return {"current_mc_anim": "Wobble" if p is mueve else "None", "current_mo_anim": "Wobble" if p is mueve else "None",
                "state_param_mc": p, "state_param_mo": p}

    return {
        "version": "1.4.7",
        "sprites_array": sprites,
        "settings_dict": {"sensitivity_limit": 3.0, "volume_limit": 0.4, "volume_delay": 1.0, "states": [ajustes(e) for e in estados]},
        "input_array": [{"state_name": e, "hot_key": Obj("InputEventKey", {"keycode": 50, "ctrl_pressed": True})} for e in estados],
        "image_manager_data": imagenes,
        "throwable": {},
    }
