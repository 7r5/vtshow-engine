"""Lo que la página del avatar necesita saber del personaje, y la revisión de que su arte esté completo.

Un avatar a medias no sale al aire: si falta un estado, una capa, o una capa no mide lo que dice el
modelo, o no coincide con el SHA-256 del manifiesto, el servidor no arranca.
"""
from __future__ import annotations

import json
import struct
from pathlib import Path

from ..arte import remix
from ..personajes.paquete import AvatarYaml, CantoYaml

REPORTAR_MS = 250


def _medidas_png(ruta: Path) -> tuple[int, int] | None:
    with ruta.open("rb") as f:
        cabecera = f.read(24)
    if cabecera[:8] != b"\x89PNG\r\n\x1a\n" or cabecera[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", cabecera[16:24])


def revisar_arte(avatar: AvatarYaml, carpeta: Path, manifiesto: list[dict] | None = None) -> tuple[dict, list[str]]:
    """(avatar_capas.json, problemas). Sin problemas = el avatar se puede dibujar completo."""
    carpeta = Path(carpeta)
    ruta = carpeta / "avatar_capas.json"
    if not ruta.is_file():
        return {}, [f"falta {ruta}: saca las capas con `vtshow arte extraer`"]
    try:
        capas = json.loads(ruta.read_text(encoding="utf-8"))
    except ValueError as e:
        return {}, [f"{ruta}: no es JSON ({e})"]
    problemas: list[str] = []
    if capas.get("formato") != remix.FORMATO:
        problemas.append(f"avatar_capas.json: formato {capas.get('formato')!r} (se esperaba {remix.FORMATO})")
        return capas, problemas
    if manifiesto is not None:
        problemas += remix.verificar(carpeta, manifiesto)
    del_modelo = {e["nombre"]: e for e in capas.get("estados", [])}
    faltan = [n for n in avatar.estados if n not in del_modelo]
    if faltan:
        problemas.append(f"el modelo no tiene los estados de avatar.yaml: {', '.join(faltan)}")
    vistas: set[str] = set()
    for nombre in avatar.estados:
        for c in (del_modelo.get(nombre) or {}).get("capas", []):
            if c["imagen"] in vistas:
                continue
            vistas.add(c["imagen"])
            archivo = carpeta / c["imagen"]
            if not archivo.is_file():
                problemas.append(f"{nombre}: falta la capa {c['imagen']}")
                continue
            medidas = _medidas_png(archivo)
            esperadas = (c["tamano"][0] * c["cuadros"], c["tamano"][1])
            if medidas != esperadas:
                problemas.append(f"{c['imagen']}: mide {medidas} y el modelo dice {esperadas}")
    return capas, problemas


def construir(avatar: AvatarYaml, canto: CantoYaml) -> dict:
    """La configuración que lee la página: el avatar.yaml y lo que su canto.yaml puede mover al avatar."""
    perfiles = [avatar.balanceo, *canto.balanceo.values()]
    return {
        "base": avatar.base,
        "estados": avatar.estados,
        "respiracion": avatar.respiracion.model_dump(),
        "flotar": avatar.flotar.model_dump(),
        "boca": avatar.boca.model_dump(),
        "balanceo": avatar.balanceo.model_dump(),
        # lo más que se puede mover en una canción: el encuadre deja ese lugar y el avatar no cambia de tamaño entre canciones
        "balanceo_maximo": {"amplitud_px": max(p.amplitud_px for p in perfiles), "rebote_px": max(p.rebote_px for p in perfiles)},
        "encuadre": avatar.encuadre.model_dump() if avatar.encuadre else None,
        "memoria": avatar.memoria.model_dump(),
        "sincronia": avatar.sincronia.model_dump(),
        "reportar_ms": REPORTAR_MS,
    }
