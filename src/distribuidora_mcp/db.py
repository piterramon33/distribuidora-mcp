"""Conexiones a SQLite.

Hay dos tipos de conexión, a propósito:

* `conexion_lectura`: abre el archivo en modo `ro` y además activa
  `PRAGMA query_only`. Las herramientas de consulta usan solo esta, así que
  aunque una consulta tuviera un error no podría modificar datos.
* `conexion_escritura`: la usan únicamente la auditoría y la confirmación de
  cambios. Abre una transacción explícita y hace commit o rollback.

Se abre una conexión por operación: SQLite conecta en microsegundos y así no
compartimos conexiones entre los hilos que usa el servidor MCP.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

RUTA_ESQUEMA = Path(__file__).with_name("schema.sql")


class BaseNoEncontrada(RuntimeError):
    """La base de datos no existe en la ruta configurada."""


def verificar_base(ruta: Path) -> None:
    if not ruta.is_file():
        raise BaseNoEncontrada(
            f"No existe la base de datos en {ruta}. "
            "Creala con: python scripts/crear_base_ejemplo.py"
        )


def _configurar(conexion: sqlite3.Connection) -> sqlite3.Connection:
    conexion.row_factory = sqlite3.Row
    conexion.execute("PRAGMA foreign_keys = ON")
    conexion.execute("PRAGMA busy_timeout = 5000")
    return conexion


@contextmanager
def conexion_lectura(ruta: Path) -> Iterator[sqlite3.Connection]:
    verificar_base(ruta)
    uri = f"{ruta.resolve().as_uri()}?mode=ro"
    conexion = _configurar(sqlite3.connect(uri, uri=True))
    conexion.execute("PRAGMA query_only = ON")
    try:
        yield conexion
    finally:
        conexion.close()


@contextmanager
def conexion_escritura(ruta: Path) -> Iterator[sqlite3.Connection]:
    """Conexión con una transacción `BEGIN IMMEDIATE`: commit al salir, rollback si falla."""
    verificar_base(ruta)
    conexion = _configurar(sqlite3.connect(ruta, isolation_level=None))
    try:
        conexion.execute("BEGIN IMMEDIATE")
        yield conexion
        conexion.execute("COMMIT")
    except BaseException:
        if conexion.in_transaction:
            conexion.execute("ROLLBACK")
        raise
    finally:
        conexion.close()


def crear_esquema(conexion: sqlite3.Connection) -> None:
    conexion.executescript(RUTA_ESQUEMA.read_text(encoding="utf-8"))
