from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from distribuidora_mcp.cambios import Cambios, hash_token
from distribuidora_mcp.errores import (
    ConflictoDeStock, ErrorToken, ErrorValidacion, EscrituraDeshabilitada, NoEncontrado,
)


class RelojFalso:
    """Reloj controlable: los tests de vencimiento no necesitan esperar."""

    def __init__(self) -> None:
        self.ahora = datetime(2026, 6, 30, 10, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.ahora

    def avanzar(self, segundos: float) -> None:
        self.ahora += timedelta(seconds=segundos)


@pytest.fixture
def reloj() -> RelojFalso:
    return RelojFalso()


@pytest.fixture
def cambios(ruta_db: Path, reloj: RelojFalso) -> Cambios:
    return Cambios(ruta_db, escritura_habilitada=True, reloj=reloj)


def _stock(ruta: Path, sku: str) -> int:
    with sqlite3.connect(ruta) as conexion:
        return conexion.execute("SELECT stock FROM productos WHERE sku = ?", (sku,)).fetchone()[0]


def _movimientos(ruta: Path) -> list[tuple]:
    with sqlite3.connect(ruta) as conexion:
        return conexion.execute(
            "SELECT sku, cantidad, stock_anterior, stock_nuevo, motivo, token_hash FROM movimientos_stock").fetchall()


def _volcado(ruta: Path) -> list[str]:
    """Todo el contenido de la base, para comprobar que no cambió nada."""
    with sqlite3.connect(ruta) as conexion:
        return list(conexion.iterdump())


# --------------------------------------------------------------------- proponer
def test_proponer_no_escribe_nada(cambios: Cambios, ruta_db: Path) -> None:
    antes = _volcado(ruta_db)
    resultado = cambios.proponer_ajuste_stock("ALM-001", 30, "Ingreso de mercadería del proveedor")
    assert _volcado(ruta_db) == antes
    assert resultado["aplicado"] is False
    assert resultado["stock_actual"] == 420
    assert resultado["stock_resultante"] == 450
    assert resultado["vence_en_segundos"] == 300
    assert resultado["vence"] == "2026-06-30T10:05:00+00:00"
    assert "420 → 450" in resultado["resumen"]
    assert cambios.pendientes() == 1


def test_proponer_acepta_cantidad_negativa(cambios: Cambios) -> None:
    resultado = cambios.proponer_ajuste_stock("ALM-001", -20, "Mercadería vencida dada de baja")
    assert resultado["stock_resultante"] == 400


def test_proponer_rechaza_stock_resultante_negativo(cambios: Cambios) -> None:
    with pytest.raises(ConflictoDeStock, match="no puede ser negativo"):
        cambios.proponer_ajuste_stock("ALM-001", -421, "Baja por rotura en depósito")
    assert cambios.pendientes() == 0


@pytest.mark.parametrize("sku, cantidad, motivo", [
    ("ALM-001", 0, "Motivo válido"),
    ("ALM-001", 10, ""),
    ("ALM 001", 10, "Motivo válido"),
    ("ALM-001", 1.5, "Motivo válido"),
])
def test_proponer_valida_entradas(cambios: Cambios, sku: str, cantidad: object, motivo: str) -> None:
    with pytest.raises(ErrorValidacion):
        cambios.proponer_ajuste_stock(sku, cantidad, motivo)


def test_proponer_sku_inexistente(cambios: Cambios) -> None:
    with pytest.raises(NoEncontrado):
        cambios.proponer_ajuste_stock("XYZ-999", 5, "Ingreso de mercadería")


# -------------------------------------------------------------------- confirmar
def test_confirmar_aplica_y_registra_el_movimiento(cambios: Cambios, ruta_db: Path) -> None:
    token = cambios.proponer_ajuste_stock("ALM-001", -20, "Mercadería vencida dada de baja")["token"]
    resultado = cambios.confirmar_cambio(token)

    assert resultado["aplicado"] is True
    assert (resultado["stock_anterior"], resultado["stock_nuevo"]) == (420, 400)
    assert _stock(ruta_db, "ALM-001") == 400
    assert _movimientos(ruta_db) == [
        ("ALM-001", -20, 420, 400, "Mercadería vencida dada de baja", hash_token(token))]
    assert cambios.pendientes() == 0


def test_el_token_sirve_una_sola_vez(cambios: Cambios, ruta_db: Path) -> None:
    token = cambios.proponer_ajuste_stock("ALM-001", 10, "Ingreso de mercadería")["token"]
    cambios.confirmar_cambio(token)
    with pytest.raises(ErrorToken, match="ya usado"):
        cambios.confirmar_cambio(token)
    assert _stock(ruta_db, "ALM-001") == 430


def test_token_vigente_un_segundo_antes_de_vencer(cambios: Cambios, reloj: RelojFalso, ruta_db: Path) -> None:
    token = cambios.proponer_ajuste_stock("ALM-001", 10, "Ingreso de mercadería")["token"]
    reloj.avanzar(299)
    cambios.confirmar_cambio(token)
    assert _stock(ruta_db, "ALM-001") == 430


def test_token_vencido_no_aplica_nada(cambios: Cambios, reloj: RelojFalso, ruta_db: Path) -> None:
    token = cambios.proponer_ajuste_stock("ALM-001", 10, "Ingreso de mercadería")["token"]
    reloj.avanzar(300)
    with pytest.raises(ErrorToken, match="venció"):
        cambios.confirmar_cambio(token)
    assert _stock(ruta_db, "ALM-001") == 420
    assert _movimientos(ruta_db) == []
    # Y tampoco queda disponible para un segundo intento.
    with pytest.raises(ErrorToken, match="ya usado"):
        cambios.confirmar_cambio(token)


def test_las_propuestas_vencidas_se_descartan(cambios: Cambios, reloj: RelojFalso) -> None:
    cambios.proponer_ajuste_stock("ALM-001", 10, "Ingreso de mercadería")
    reloj.avanzar(301)
    cambios.proponer_ajuste_stock("ALM-002", 5, "Ingreso de mercadería")
    assert cambios.pendientes() == 1


def test_token_inventado(cambios: Cambios) -> None:
    with pytest.raises(ErrorToken):
        cambios.confirmar_cambio("x" * 32)


def test_token_con_formato_invalido(cambios: Cambios) -> None:
    with pytest.raises(ErrorValidacion):
        cambios.confirmar_cambio("abc")


def test_si_el_stock_cambio_desde_la_propuesta_no_aplica(cambios: Cambios, ruta_db: Path) -> None:
    primero = cambios.proponer_ajuste_stock("ALM-001", -400, "Despacho a sucursal")["token"]
    segundo = cambios.proponer_ajuste_stock("ALM-001", -100, "Despacho a otra sucursal")["token"]
    cambios.confirmar_cambio(primero)  # stock: 420 -> 20
    with pytest.raises(ConflictoDeStock, match="cambió desde la propuesta"):
        cambios.confirmar_cambio(segundo)  # habría quedado en -80
    assert _stock(ruta_db, "ALM-001") == 20
    assert len(_movimientos(ruta_db)) == 1


def test_el_token_no_queda_guardado_en_la_base(cambios: Cambios, ruta_db: Path) -> None:
    token = cambios.proponer_ajuste_stock("ALM-001", 10, "Ingreso de mercadería")["token"]
    cambios.confirmar_cambio(token)
    assert not any(token in linea for linea in _volcado(ruta_db))


# ------------------------------------------------------------- modo solo lectura
def test_modo_solo_lectura_rechaza_proponer_y_confirmar(ruta_db: Path) -> None:
    solo_lectura = Cambios(ruta_db, escritura_habilitada=False)
    antes = _volcado(ruta_db)
    with pytest.raises(EscrituraDeshabilitada, match="DISTRIBUIDORA_PERMITIR_ESCRITURA=si"):
        solo_lectura.proponer_ajuste_stock("ALM-001", 10, "Ingreso de mercadería")
    with pytest.raises(EscrituraDeshabilitada):
        solo_lectura.confirmar_cambio("x" * 32)
    assert solo_lectura.pendientes() == 0
    assert _volcado(ruta_db) == antes
