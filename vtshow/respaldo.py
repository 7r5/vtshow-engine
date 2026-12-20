"""Respaldo y restauración de las bases con la API de respaldo de SQLite.

Copiar el archivo vivo en modo WAL puede dar una copia inconsistente; la API
de respaldo no. Cada copia se verifica con integrity_check antes de darla
por buena, y se conservan las N más recientes.
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from .reloj import Reloj


class RespaldoInvalido(RuntimeError):
    pass


def _lado(ruta: Path, sufijo: str) -> Path:
    return ruta.with_name(ruta.name + sufijo)


def _integridad(ruta: Path, *, inmutable: bool = True) -> None:
    # Con inmutable=True, el archivo tal cual, sin escribir nada en él
    # (immutable): comprobar un respaldo no debe exigir poder escribir en su
    # carpeta. Los respaldos se montan de solo lectura al restaurar (ver
    # docs/despliegue-nas.md) y ahí SQLite no puede abrirlos ni siquiera con
    # mode=ro («unable to open database file», verificado en el NAS el
    # 2026-12-19); immutable=1 sí, porque las bases vivas corren en WAL y sus
    # respaldos llevan la marca WAL, que exige crear un -shm al abrir normal.
    # immutable=1 es seguro solo porque antes se rechaza cualquier origen
    # con un -wal al lado (ver restaurar): sin -wal no hay nada fuera del
    # archivo principal que la comprobación se pueda saltar.
    # Con inmutable=False se abre normal: sirve para el temporal ya copiado
    # en la carpeta destino (escribible), que es el archivo que de verdad se
    # va a instalar.
    if inmutable:
        con = sqlite3.connect(f"file:{quote(str(ruta))}?immutable=1", uri=True)
    else:
        con = sqlite3.connect(ruta)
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


def _destino_bloqueado(destino: Path) -> bool:
    """True solo si otra conexión (p. ej. el Núcleo) tiene la base destino abierta.

    Un destino dañado no está bloqueado: abrirlo truena con DatabaseError
    («file is not a database», «database disk image is malformed»), y
    restaurar sobre una base dañada es justo para lo que existe el comando,
    así que ese error no debe frenar ni disfrazarse de bloqueo. Solo un
    error de ocupado/bloqueado (BUSY/LOCKED, o «locked» en el mensaje)
    cuenta como bloqueo; cualquier otro DatabaseError regresa False y la
    instalación atómica de `restaurar` sigue su curso.
    """
    try:
        con = sqlite3.connect(destino, timeout=0)
        try:
            con.execute("BEGIN EXCLUSIVE")
            con.execute("ROLLBACK")
        finally:
            con.close()
    except sqlite3.DatabaseError as e:
        codigo = getattr(e, "sqlite_errorcode", None)
        return codigo in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or "locked" in str(e).lower()
    return False


def restaurar(respaldo: Path | str, destino: Path | str, forzar: bool = False) -> Path:
    """Restaura `destino` desde un archivo de respaldo.

    El origen debe ser un archivo de respaldo suelto (el que produce
    `respaldar`), no una base viva: si tiene un `-wal` al lado se rechaza,
    porque ese -wal puede guardar datos que immutable=1 no vería y que la
    copia del archivo principal perdería. La instalación es atómica: se
    copia a un temporal en la carpeta destino, se corre integrity_check
    sobre ese temporal y recién entonces se hace os.replace sobre el
    destino. Si el destino tiene un `-wal` al lado o está bloqueado (el
    Núcleo corriendo), se niega: hay que detener el Núcleo primero.
    """
    respaldo, destino = Path(respaldo), Path(destino)
    if _lado(respaldo, "-wal").exists():
        raise RespaldoInvalido(
            f"{respaldo} tiene un -wal al lado: eso es una base viva, no un archivo "
            "de respaldo; el origen de restaurar debe ser un respaldo sin -wal")
    _integridad(respaldo)
    if destino.exists() and not forzar:
        raise FileExistsError(f"{destino} ya existe; usa forzar=True para reemplazarla")
    destino.parent.mkdir(parents=True, exist_ok=True)
    if _lado(destino, "-wal").exists():
        raise RespaldoInvalido(
            f"{destino} tiene un -wal al lado: puede haber datos sin pasar a la base "
            "(¿el Núcleo está corriendo?); detén el Núcleo antes de restaurar")
    if destino.exists() and _destino_bloqueado(destino):
        raise RespaldoInvalido(
            f"{destino} está bloqueada por otro proceso (¿el Núcleo está corriendo?); "
            "detén el Núcleo antes de restaurar")
    fd, nombre_temporal = tempfile.mkstemp(dir=destino.parent, prefix=destino.name + ".", suffix=".tmp")
    os.close(fd)
    temporal = Path(nombre_temporal)
    try:
        shutil.copy2(respaldo, temporal)
        _integridad(temporal, inmutable=False)
        os.replace(temporal, destino)
    finally:
        for candidato in (temporal, _lado(temporal, "-wal"), _lado(temporal, "-shm")):
            if candidato.exists():
                candidato.unlink()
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
