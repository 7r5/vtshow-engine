"""Ejecutor de migraciones: aplica cada archivo una sola vez, en orden.

Guarda el SHA-256 de cada migración aplicada. Si alguien edita una migración
ya aplicada, el arranque falla en vez de dejar dos bases distintas con la
misma versión.
"""
from __future__ import annotations

import hashlib
from importlib import resources
from typing import Literal

from .conexion import Base

Tipo = Literal["personaje", "anfitrion"]


class MigracionAlterada(RuntimeError):
    pass


def _archivos(tipo: Tipo) -> list[tuple[str, str]]:
    carpeta = resources.files("vtshow.db") / "migraciones" / tipo
    salida = []
    for entrada in sorted(carpeta.iterdir(), key=lambda e: e.name):
        if entrada.name.endswith(".sql"):
            salida.append((entrada.name.removesuffix(".sql"), entrada.read_text(encoding="utf-8")))
    return salida


def migrar(base: Base, tipo: Tipo, ahora: int) -> list[str]:
    """Aplica las migraciones pendientes. Regresa las versiones aplicadas."""
    base.ejecutar(
        "CREATE TABLE IF NOT EXISTS _migraciones ("
        " version TEXT PRIMARY KEY, sha256 TEXT NOT NULL, aplicada_en INTEGER NOT NULL) STRICT"
    )
    aplicadas = {f["version"]: f["sha256"] for f in base.todos("SELECT version, sha256 FROM _migraciones")}
    nuevas = []
    for version, sql in _archivos(tipo):
        huella = hashlib.sha256(sql.encode("utf-8")).hexdigest()
        if version in aplicadas:
            if aplicadas[version] != huella:
                raise MigracionAlterada(
                    f"La migración {tipo}/{version} cambió después de aplicarse. "
                    "Crea una migración nueva en vez de editar una aplicada.")
            continue
        script = (
            "BEGIN IMMEDIATE;\n" + sql +
            f"\nINSERT INTO _migraciones (version, sha256, aplicada_en) VALUES ('{version}', '{huella}', {int(ahora)});"
            "\nCOMMIT;"
        )
        try:
            base.script(script)
        except Exception:
            if base.en_transaccion:
                base.conexion.execute("ROLLBACK")
            raise
        nuevas.append(version)
    return nuevas
