from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from distribuidora_mcp.auditoria import MARCA_OCULTO, MAX_LARGO_RESULTADO, Auditoria


def _filas(ruta: Path) -> list[sqlite3.Row]:
    with sqlite3.connect(ruta) as conexion:
        conexion.row_factory = sqlite3.Row
        return conexion.execute("SELECT * FROM auditoria ORDER BY id").fetchall()


def test_registra_herramienta_parametros_resultado_y_fecha(ruta_db: Path) -> None:
    fijo = datetime(2026, 6, 30, 12, 0, tzinfo=timezone.utc)
    Auditoria(ruta_db, reloj=lambda: fijo).registrar(
        "stock_producto", {"sku": "ALM-001"}, '{"stock": 420}', ok=True)

    [fila] = _filas(ruta_db)
    assert fila["herramienta"] == "stock_producto"
    assert json.loads(fila["parametros"]) == {"sku": "ALM-001"}
    assert fila["resultado"] == '{"stock": 420}'
    assert fila["ok"] == 1
    assert fila["fecha"] == "2026-06-30T12:00:00+00:00"


def test_nunca_guarda_el_token(ruta_db: Path) -> None:
    Auditoria(ruta_db).registrar("confirmar_cambio", {"token": "secreto-123456789012"}, "error", ok=False)
    [fila] = _filas(ruta_db)
    assert "secreto" not in fila["parametros"]
    assert json.loads(fila["parametros"]) == {"token": MARCA_OCULTO}
    assert fila["ok"] == 0


def test_oculta_el_token_tambien_en_el_resultado(ruta_db: Path) -> None:
    resultado = json.dumps({"token": "secreto-123456789012", "stock_resultante": 450})
    Auditoria(ruta_db).registrar("proponer_ajuste_stock", {"sku": "ALM-001"}, resultado, ok=True)
    [fila] = _filas(ruta_db)
    assert "secreto" not in fila["resultado"]
    assert json.loads(fila["resultado"]) == {"token": MARCA_OCULTO, "stock_resultante": 450}


def test_resultado_que_no_es_json_queda_igual(ruta_db: Path) -> None:
    Auditoria(ruta_db).registrar("stock_producto", {}, "ERROR NoEncontrado: no existe", ok=False)
    assert _filas(ruta_db)[0]["resultado"] == "ERROR NoEncontrado: no existe"


def test_recorta_resultados_largos(ruta_db: Path) -> None:
    Auditoria(ruta_db).registrar("buscar_producto", {"texto": "a"}, "x" * 10_000, ok=True)
    [fila] = _filas(ruta_db)
    assert len(fila["resultado"]) < 10_000
    assert fila["resultado"].startswith("x" * MAX_LARGO_RESULTADO)
    assert "recortado" in fila["resultado"]


def test_si_no_puede_escribir_lo_avisa_por_log_sin_romper(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.ERROR):
        Auditoria(tmp_path / "no-existe.db").registrar("stock_producto", {}, "", ok=True)
    assert "No se pudo registrar la auditoría" in caplog.text
