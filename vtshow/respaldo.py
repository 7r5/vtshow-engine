"""Respaldo y restauración de las bases con la API de respaldo de SQLite.

Copiar el archivo vivo en modo WAL puede dar una copia inconsistente; la API
de respaldo no. Cada copia se verifica con integrity_check antes de darla
por buena, y se conservan las N más recientes.
"""
from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from .reloj import Reloj


class RespaldoInvalido(RuntimeError):
    pass


def _integridad(ruta: Path) -> None:
    # El archivo tal cual, sin escribir nada en él (immutable): comprobar un
    # respaldo no debe exigir poder escribir en su carpeta. Los respaldos se
    # montan de solo lectura al restaurar (ver docs/despliegue-nas.md) y ahí
    # SQLite no puede abrirlos ni siquiera con mode=ro («unable to open
    # database file», verificado en el NAS el 2026-12-19); immutable=1 sí.
    # Es seguro aquí porque _integridad solo se aplica a respaldos: archivos
    # sueltos de la API de respaldo, sin -wal ni -shm que hagan falta.
    con = sqlite3.connect(f"file:{quote(str(ruta))}?immutable=1", uri=True)
    try:
        resultado = con.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        con.close()
    if resultado != "ok":
        raise RespaldoInvalido(f"{ruta}: integrity_check dijo «{resultado}»")


def respaldar(origen: Path | str, destino_dir: Path | str, reloj: Reloj, conservar: int = 72,
              prefijo: str | None = None) -> Path:
    origen, destino_dir = Path(origen), Path(destino_dir)
    destino_dir.mkdir(parents=True, exist_ok=True)
    marca = datetime.fromtimestamp(reloj.ahora() / 1000, timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    nombre = prefijo or origen.stem
    final = destino_dir / f"{nombre}-{marca}.db"
    temporal = final.with_suffix(".tmp")
    src = sqlite3.connect(origen)
    dst = sqlite3.connect(temporal)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    _integridad(temporal)
    temporal.replace(final)
    copias = sorted(destino_dir.glob(f"{nombre}-*.db"))
    for vieja in copias[:-conservar] if conservar > 0 else []:
        vieja.unlink()
    return final


def restaurar(respaldo: Path | str, destino: Path | str, forzar: bool = False) -> Path:
    respaldo, destino = Path(respaldo), Path(destino)
    _integridad(respaldo)
    if destino.exists() and not forzar:
        raise FileExistsError(f"{destino} ya existe; usa forzar=True para reemplazarla")
    destino.parent.mkdir(parents=True, exist_ok=True)
    for extra in (destino.with_name(destino.name + "-wal"), destino.with_name(destino.name + "-shm")):
        if extra.exists():
            extra.unlink()
    shutil.copy2(respaldo, destino)
    return destino


def respaldar_todo(datos: Path | str, destino_dir: Path | str, reloj: Reloj, conservar: int = 72) -> list[Path]:
    """El anfitrión y cada personaje, en subcarpetas separadas."""
    datos, destino_dir = Path(datos), Path(destino_dir)
    hechos = []
    if (datos / "anfitrion.db").is_file():
        hechos.append(respaldar(datos / "anfitrion.db", destino_dir / "anfitrion", reloj, conservar))
    for base in sorted((datos / "personajes").glob("*/nucleo.db")):
        slug = base.parent.name
        hechos.append(respaldar(base, destino_dir / slug, reloj, conservar, prefijo=f"{slug}-nucleo"))
    return hechos
