from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from distribuidora_mcp.datos_ejemplo import crear_base

# Fecha de corte fija: los tests no dependen del día en que se corren.
FECHA_CORTE = date(2026, 6, 30)


@pytest.fixture(scope="session")
def base_plantilla(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Genera la base una sola vez por sesión de tests."""
    ruta = tmp_path_factory.mktemp("plantilla") / "distribuidora.db"
    crear_base(ruta, hasta=FECHA_CORTE, semilla=42)
    return ruta


@pytest.fixture
def ruta_db(base_plantilla: Path, tmp_path: Path) -> Path:
    """Copia fresca de la base para cada test, así ningún test afecta a otro."""
    destino = tmp_path / "distribuidora.db"
    destino.write_bytes(base_plantilla.read_bytes())
    return destino
