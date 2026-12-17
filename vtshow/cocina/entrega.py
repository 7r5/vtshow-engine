"""La entrega verificada: «sin esto, no está entregada».

Una canción está entregada cuando, en la PC, existen y coinciden la copia de
sistema (`canciones/cancion-<id>-completa.mp3`) y la copia con nombre legible
(`canciones-con-nombre/<id> - <Título> (completa).mp3`), con el MISMO SHA-256,
leído de nuevo del disco después de copiar. La voz guía se copia y verifica igual.
"""
from __future__ import annotations

import hashlib
import os
import re
import time
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path

_PROHIBIDOS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_RESERVADOS = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
MAX_TITULO = 80


def reemplazar(origen: Path, destino: Path, intentos: int = 8, espera_s: float = 0.4, dormir=None) -> None:
    """`os.replace` con paciencia: en Windows un antivirus, el indexador o un reproductor pueden tener el archivo
    abierto un instante (PermissionError) y soltarlo enseguida. Si no se suelta, el error sale tal cual."""
    for i in range(intentos):
        try:
            os.replace(origen, destino)
            return
        except PermissionError:
            if i == intentos - 1:
                raise
            (dormir or time.sleep)(espera_s * (i + 1))


class EntregaRota(Exception):
    """Algo de la entrega no se pudo verificar: la canción NO se reporta como lista."""


def sha256_archivo(ruta: Path) -> str:
    h = hashlib.sha256()
    with open(ruta, "rb") as f:
        for bloque in iter(lambda: f.read(1 << 20), b""):
            h.update(bloque)
    return h.hexdigest()


def titulo_legible(titulo: str | None, kid: int) -> str:
    """El título como nombre de archivo. Viene de lo que escribió un fan: sin rutas, sin nombres
    reservados de Windows, sin caracteres de control."""
    t = " ".join(unicodedata.normalize("NFC", titulo or "").split())        # saltos y tabuladores → un espacio
    t = " ".join(_PROHIBIDOS.sub("", t).split())[:MAX_TITULO].strip(" .")
    if not t or t.split(".")[0].strip().upper() in _RESERVADOS:
        return f"Canción {kid}"
    return t


def nombre_con_titulo(kid: int, titulo: str | None) -> str:
    return f"{kid:02d} - {titulo_legible(titulo, kid)} (completa).mp3"


def copiar_atomico(origen: Path, destino: Path) -> None:
    """Copia a un temporal en la misma carpeta y lo renombra ya completo: nadie lee un archivo a medias."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    tmp = destino.with_name(f".{destino.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(origen, "rb") as a, open(tmp, "wb") as b:
            for bloque in iter(lambda: a.read(1 << 20), b""):
                b.write(bloque)
            b.flush()
            os.fsync(b.fileno())
        reemplazar(tmp, destino)
    finally:
        tmp.unlink(missing_ok=True)


@dataclass(frozen=True)
class Mezcla:
    sha256: str
    sistema: Path
    con_nombre: Path


def entregar_mezcla(sistema: Path, con_nombre_dir: Path, kid: int, titulo: str | None, *,
                    copia_previa: Path | None = None, origen: Path | None = None) -> Mezcla:
    """Deja las dos copias de la mezcla con el mismo SHA-256, o levanta EntregaRota.

    `copia_previa`: la copia con nombre que la cocina haya hecho por su cuenta. Se renombra al nombre
    correcto si es del mismo trabajo, para no dejar un archivo suelto; si no existe, se copia desde la
    de sistema. `origen`: la mezcla donde nació, si se conoce; también tiene que coincidir."""
    if not sistema.is_file() or sistema.stat().st_size == 0:
        raise EntregaRota(f"falta la mezcla de sistema o está vacía: {sistema}")
    destino = con_nombre_dir / nombre_con_titulo(kid, titulo)
    con_nombre_dir.mkdir(parents=True, exist_ok=True)
    if copia_previa and copia_previa.is_file() and copia_previa.parent == con_nombre_dir \
            and copia_previa.name.startswith(f"{kid:02d} - ") and copia_previa != destino:
        reemplazar(copia_previa, destino)          # la hizo la cocina de este trabajo con otro nombre
    elif not destino.is_file():
        copiar_atomico(sistema, destino)
    return verificar_mezcla(sistema, destino, kid, titulo, origen=origen, rehacer=True)


def verificar_mezcla(sistema: Path, destino: Path, kid: int, titulo: str | None, *,
                     origen: Path | None = None, rehacer: bool = False) -> Mezcla:
    sha = sha256_archivo(sistema)
    if not destino.is_file() or sha256_archivo(destino) != sha:
        if not rehacer:
            raise EntregaRota(f"las dos copias no coinciden: {sistema.name} y {destino.name}")
        copiar_atomico(sistema, destino)            # una sola vez: la copia legible puede ser de una corrida vieja
        if sha256_archivo(destino) != sha:
            raise EntregaRota(f"las dos copias no coinciden después de copiar: {sistema.name} y {destino.name}")
    if origen is not None and origen.is_file() and sha256_archivo(origen) != sha:
        raise EntregaRota(f"la copia de sistema no es la mezcla original ({origen.name})")
    return Mezcla(sha, sistema, destino)


def entregar_guia(origen: Path, destino: Path) -> str:
    """Copia la voz guía y devuelve su SHA-256, verificado en origen y destino."""
    if not origen.is_file() or origen.stat().st_size == 0:
        raise EntregaRota(f"falta la voz guía o está vacía: {origen}")
    copiar_atomico(origen, destino)
    sha = sha256_archivo(origen)
    if sha256_archivo(destino) != sha:
        raise EntregaRota(f"la voz guía copiada no coincide con su origen: {destino.name}")
    return sha
