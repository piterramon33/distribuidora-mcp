from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

import pytest

from distribuidora_mcp.datos_ejemplo import CLIENTES, PRODUCTOS, crear_base
from tests.conftest import FECHA_CORTE


def _contar(ruta: Path, tabla: str) -> int:
    with sqlite3.connect(ruta) as conexion:
        return conexion.execute(f"SELECT COUNT(*) FROM {tabla}").fetchone()[0]


def test_crea_todas_las_tablas_con_datos(ruta_db: Path) -> None:
    assert _contar(ruta_db, "productos") == len(PRODUCTOS) == 60
    assert _contar(ruta_db, "clientes") == len(CLIENTES)
    assert _contar(ruta_db, "pedidos") == 300
    assert _contar(ruta_db, "pedido_items") > 300
    assert _contar(ruta_db, "movimientos_stock") == 0
    assert _contar(ruta_db, "auditoria") == 0


def test_skus_unicos_y_fechas_dentro_del_rango(ruta_db: Path) -> None:
    assert len({p[0] for p in PRODUCTOS}) == len(PRODUCTOS)
    with sqlite3.connect(ruta_db) as conexion:
        minima, maxima = conexion.execute("SELECT MIN(fecha), MAX(fecha) FROM pedidos").fetchone()
    assert date.fromisoformat(maxima) <= FECHA_CORTE
    assert (FECHA_CORTE - date.fromisoformat(minima)).days < 180


def test_hay_pedidos_en_todos_los_estados(ruta_db: Path) -> None:
    with sqlite3.connect(ruta_db) as conexion:
        estados = {fila[0] for fila in conexion.execute("SELECT DISTINCT estado FROM pedidos")}
    assert estados == {"pendiente", "confirmado", "en_preparacion", "enviado", "entregado", "cancelado"}


def test_es_deterministica(tmp_path: Path) -> None:
    a, b = tmp_path / "a.db", tmp_path / "b.db"
    crear_base(a, hasta=FECHA_CORTE, semilla=7)
    crear_base(b, hasta=FECHA_CORTE, semilla=7)
    consulta = "SELECT * FROM pedido_items ORDER BY pedido_id, sku"
    with sqlite3.connect(a) as ca, sqlite3.connect(b) as cb:
        assert ca.execute(consulta).fetchall() == cb.execute(consulta).fetchall()


def test_no_pisa_una_base_existente_sin_forzar(ruta_db: Path) -> None:
    with pytest.raises(FileExistsError):
        crear_base(ruta_db, hasta=FECHA_CORTE)
    crear_base(ruta_db, hasta=FECHA_CORTE, forzar=True)
    assert _contar(ruta_db, "productos") == 60
