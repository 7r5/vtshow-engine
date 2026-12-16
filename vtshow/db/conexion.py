"""Conexión única por archivo, con transacciones explícitas.

Solo el Núcleo abre las bases. Cada base tiene una conexión y un candado:
a esta escala (una tarea cada 20–40 s) serializar es más simple y más
seguro que repartir conexiones.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from ..errores import traducir

VERSION_MINIMA = (3, 38, 0)


def _version_sqlite() -> tuple[int, ...]:
    return tuple(int(x) for x in sqlite3.sqlite_version.split("."))


def a_json(valor: Any) -> str:
    return json.dumps(valor, ensure_ascii=False, separators=(",", ":"))


def de_json(texto: str | None, por_defecto: Any = None) -> Any:
    if texto is None:
        return por_defecto
    return json.loads(texto)


class Base:
    def __init__(self, ruta: str | Path):
        if _version_sqlite() < VERSION_MINIMA:
            raise RuntimeError(f"vtshow requiere SQLite >= 3.38 (hay {sqlite3.sqlite_version})")
        self.ruta = str(ruta)
        if self.ruta != ":memory:":
            Path(self.ruta).parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(self.ruta, isolation_level=None, check_same_thread=False, timeout=5)
        self._con.row_factory = sqlite3.Row
        self._con.execute("PRAGMA foreign_keys = ON")
        self._con.execute("PRAGMA busy_timeout = 5000")
        if self.ruta != ":memory:":
            self._con.execute("PRAGMA journal_mode = WAL")
            self._con.execute("PRAGMA synchronous = NORMAL")
        self._candado = threading.RLock()
        self._profundidad = 0
        self._savepoints = 0

    # ── transacciones ─────────────────────────────────────────────

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """BEGIN IMMEDIATE; anidada = SAVEPOINT. Todo o nada."""
        with self._candado:
            if self._profundidad == 0:
                self._con.execute("BEGIN IMMEDIATE")
                nombre = None
            else:
                self._savepoints += 1
                nombre = f"sp{self._savepoints}"
                self._con.execute(f"SAVEPOINT {nombre}")
            self._profundidad += 1
            try:
                yield self._con
            except BaseException:
                self._profundidad -= 1
                if nombre is None:
                    self._con.execute("ROLLBACK")
                else:
                    self._con.execute(f"ROLLBACK TO {nombre}")
                    self._con.execute(f"RELEASE {nombre}")
                raise
            else:
                self._profundidad -= 1
                if nombre is None:
                    self._con.execute("COMMIT")
                else:
                    self._con.execute(f"RELEASE {nombre}")

    # ── consultas ─────────────────────────────────────────────────

    def ejecutar(self, sql: str, params: tuple | dict = ()) -> sqlite3.Cursor:
        with self._candado:
            try:
                return self._con.execute(sql, params)
            except sqlite3.IntegrityError as e:
                raise traducir(e) from e

    def uno(self, sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
        with self._candado:
            return self.ejecutar(sql, params).fetchone()

    def todos(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        with self._candado:
            return self.ejecutar(sql, params).fetchall()

    def valor(self, sql: str, params: tuple | dict = ()) -> Any:
        fila = self.uno(sql, params)
        return None if fila is None else fila[0]

    def script(self, sql: str) -> None:
        with self._candado:
            self._con.executescript(sql)

    @property
    def en_transaccion(self) -> bool:
        return self._con.in_transaction

    def cerrar(self) -> None:
        with self._candado:
            self._con.close()

    # Acceso de bajo nivel para respaldos y migraciones.
    @property
    def conexion(self) -> sqlite3.Connection:
        return self._con


def fila_a_dict(fila: sqlite3.Row | None) -> dict | None:
    return None if fila is None else {k: fila[k] for k in fila.keys()}
