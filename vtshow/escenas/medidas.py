"""Ancho y alto de una imagen o un video, leyendo solo su cabecera (sin dependencias).

PNG, JPEG, WebP, WebM y MP4: lo que usan las escenas. Lo que no se sabe medir regresa None."""
from __future__ import annotations

import struct
from pathlib import Path

_EBML_CONTENEDORES = {0x18538067, 0x1654AE6B, 0xAE, 0xE0}  # Segment, Tracks, TrackEntry, Video
_LEER = 4 * 1024 * 1024


def _png(b: bytes) -> tuple[int, int] | None:
    if b[:8] == b"\x89PNG\r\n\x1a\n" and b[12:16] == b"IHDR":
        return struct.unpack(">II", b[16:24])
    return None


def _jpeg(b: bytes) -> tuple[int, int] | None:
    if b[:2] != b"\xff\xd8":
        return None
    i = 2
    while i + 9 < len(b):
        if b[i] != 0xFF:
            i += 1
            continue
        marca = b[i + 1]
        if 0xC0 <= marca <= 0xCF and marca not in (0xC4, 0xC8, 0xCC):
            alto, ancho = struct.unpack(">HH", b[i + 5:i + 9])
            return ancho, alto
        if marca == 0xFF or 0xD0 <= marca <= 0xD9 or marca == 0x01:
            i += 1 if marca == 0xFF else 2
            continue
        i += 2 + struct.unpack(">H", b[i + 2:i + 4])[0]
    return None


def _webp(b: bytes) -> tuple[int, int] | None:
    if b[:4] != b"RIFF" or b[8:12] != b"WEBP":
        return None
    tipo = b[12:16]
    if tipo == b"VP8X":
        return (int.from_bytes(b[24:27], "little") + 1, int.from_bytes(b[27:30], "little") + 1)
    if tipo == b"VP8 ":
        ancho, alto = struct.unpack("<HH", b[26:30])
        return ancho & 0x3FFF, alto & 0x3FFF
    if tipo == b"VP8L":
        n = int.from_bytes(b[21:25], "little")
        return (n & 0x3FFF) + 1, ((n >> 14) & 0x3FFF) + 1
    return None


def _vint(b: bytes, i: int, *, marca: bool) -> tuple[int, int] | None:
    """Un entero de largo variable de EBML. `marca`: conservar el bit de largo (así se escriben los ID)."""
    if i >= len(b) or b[i] == 0:
        return None
    largo = 8 - b[i].bit_length() + 1
    if i + largo > len(b):
        return None
    valor = int.from_bytes(b[i:i + largo], "big")
    if not marca:
        valor &= (1 << (7 * largo)) - 1
        if valor == (1 << (7 * largo)) - 1:
            valor = -1          # «de largo desconocido» (así graban los navegadores)
    return valor, i + largo


def _webm(b: bytes) -> tuple[int, int] | None:
    if b[:4] != b"\x1aE\xdf\xa3":
        return None
    medidas: dict[int, int] = {}
    i = 0
    while i < len(b):
        ident = _vint(b, i, marca=True)
        if ident is None:
            break
        largo = _vint(b, ident[1], marca=False)
        if largo is None:
            break
        inicio = largo[1]
        if ident[0] in (0xB0, 0xBA):                       # PixelWidth, PixelHeight
            medidas[ident[0]] = int.from_bytes(b[inicio:inicio + largo[0]], "big")
            if len(medidas) == 2:
                return medidas[0xB0], medidas[0xBA]
        if ident[0] in _EBML_CONTENEDORES or largo[0] < 0:
            i = inicio                                     # se entra
        else:
            i = inicio + largo[0]
    return None


def _mp4(ruta: Path) -> tuple[int, int] | None:
    """El tkhd de la pista de video: ancho y alto en punto fijo 16.16 al final de la caja."""
    def cajas(f, desde: int, hasta: int):
        i = desde
        while i + 8 <= hasta:
            f.seek(i)
            tam, tipo = struct.unpack(">I4s", f.read(8))
            cabecera = 8
            if tam == 1:
                tam, cabecera = struct.unpack(">Q", f.read(8))[0], 16
            elif tam == 0:
                tam = hasta - i
            if tam < cabecera:
                return
            yield tipo, i + cabecera, i + tam
            i += tam

    with ruta.open("rb") as f:
        fin = ruta.stat().st_size
        for tipo, a, z in cajas(f, 0, fin):
            if tipo != b"moov":
                continue
            for t2, a2, z2 in cajas(f, a, z):
                if t2 != b"trak":
                    continue
                for t3, _, z3 in cajas(f, a2, z2):
                    if t3 != b"tkhd":
                        continue
                    f.seek(z3 - 8)
                    ancho, alto = struct.unpack(">II", f.read(8))
                    if ancho and alto:
                        return ancho >> 16, alto >> 16
    return None


def medir(ruta: Path) -> tuple[int, int] | None:
    ruta = Path(ruta)
    with ruta.open("rb") as f:
        b = f.read(_LEER)
    if b[4:8] == b"ftyp":
        return _mp4(ruta)
    for leer in (_png, _jpeg, _webp, _webm):
        medidas = leer(b)
        if medidas:
            return medidas
    return None
