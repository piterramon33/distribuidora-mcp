from __future__ import annotations

from datetime import date

import pytest

from distribuidora_mcp import validacion as v
from distribuidora_mcp.errores import ErrorValidacion


@pytest.mark.parametrize("entrada, esperado", [
    ("aceite", "aceite"),
    ("  harina   000 ", "harina 000"),
])
def test_texto_busqueda_normaliza(entrada: str, esperado: str) -> None:
    assert v.texto_busqueda(entrada) == esperado


@pytest.mark.parametrize("entrada", ["", "a", "x" * 51, None, 123])
def test_texto_busqueda_rechaza(entrada: object) -> None:
    with pytest.raises(ErrorValidacion):
        v.texto_busqueda(entrada)


def test_sku_normaliza_a_mayusculas() -> None:
    assert v.sku(" alm-001 ") == "ALM-001"


@pytest.mark.parametrize("entrada", ["", "AB", "ALM 001", "ALM-001'; DROP TABLE productos;--", "-ALM", 7])
def test_sku_rechaza(entrada: object) -> None:
    with pytest.raises(ErrorValidacion):
        v.sku(entrada)


@pytest.mark.parametrize("entrada, esperado", [
    ("pendiente", "pendiente"),
    ("Entregado", "entregado"),
    ("en preparacion", "en_preparacion"),
])
def test_estado_normaliza(entrada: str, esperado: str) -> None:
    assert v.estado_pedido(entrada) == esperado


def test_estado_rechaza_lista_los_permitidos() -> None:
    with pytest.raises(ErrorValidacion, match="Estados permitidos: pendiente"):
        v.estado_pedido("perdido")


@pytest.mark.parametrize("entrada", [0, -1, 101, True, 2.5, "10"])
def test_limite_rechaza(entrada: object) -> None:
    with pytest.raises(ErrorValidacion):
        v.limite(entrada)


def test_limite_acepta_bordes() -> None:
    assert v.limite(1) == 1
    assert v.limite(100) == 100


@pytest.mark.parametrize("entrada", ["2026-13-01", "2026-02-30", "01/06/2026", "2026-6-1", "", None])
def test_fecha_rechaza(entrada: object) -> None:
    with pytest.raises(ErrorValidacion):
        v.fecha(entrada, "desde")


def test_periodo_valido() -> None:
    assert v.periodo("2026-01-01", "2026-01-31") == (date(2026, 1, 1), date(2026, 1, 31))
    assert v.periodo("2026-01-01", "2026-01-01") == (date(2026, 1, 1), date(2026, 1, 1))


def test_periodo_invertido() -> None:
    with pytest.raises(ErrorValidacion, match="posterior"):
        v.periodo("2026-02-01", "2026-01-01")


def test_periodo_demasiado_largo() -> None:
    v.periodo("2025-01-01", "2026-01-01")  # 366 días: justo en el borde
    with pytest.raises(ErrorValidacion, match="366"):
        v.periodo("2025-01-01", "2026-01-02")


def test_cantidad_acepta_positivos_y_negativos() -> None:
    assert v.cantidad_ajuste(10) == 10
    assert v.cantidad_ajuste(-5) == -5


@pytest.mark.parametrize("entrada", [0, 100_001, -100_001, 1.5, True, "3"])
def test_cantidad_rechaza(entrada: object) -> None:
    with pytest.raises(ErrorValidacion):
        v.cantidad_ajuste(entrada)


@pytest.mark.parametrize("entrada", ["", "abc", "x" * 201, None])
def test_motivo_rechaza(entrada: object) -> None:
    with pytest.raises(ErrorValidacion):
        v.motivo(entrada)


@pytest.mark.parametrize("entrada", ["corto", "token con espacios 1234567", "a" * 65, None])
def test_token_rechaza_formato(entrada: object) -> None:
    with pytest.raises(ErrorValidacion):
        v.token(entrada)


# ---------------------------------------------------------------------- remitos
def test_numero_remito_normaliza() -> None:
    assert v.numero_remito(" a-4512 ") == "A-4512"


@pytest.mark.parametrize("entrada", ["", "45 12", "4512; DROP", "x" * 21, 4512, None])
def test_numero_remito_rechaza(entrada: object) -> None:
    with pytest.raises(ErrorValidacion):
        v.numero_remito(entrada)


def test_renglones_remito_normaliza() -> None:
    assert v.renglones_remito([{"sku": " alm-001 ", "cantidad": 3}]) == [("ALM-001", 3)]


@pytest.mark.parametrize("entrada, mensaje", [
    ([], "entre 1 y 20"),
    ("ALM-001", "entre 1 y 20"),
    ([{"sku": f"ALM-{n:03}", "cantidad": 1} for n in range(21)], "entre 1 y 20"),
    (["ALM-001"], "Renglón 1"),
    ([{"sku": "ALM-001", "cantidad": 5}, {"sku": "ALM-002"}], "Renglón 2"),
    ([{"sku": "ALM-001", "cantidad": 0}], "no puede ser 0"),
    ([{"sku": "ALM-001", "cantidad": True}], "número entero"),
    ([{"sku": "ALM-001", "cantidad": -5}], "positiva"),
    ([{"sku": "ALM-001", "cantidad": 5}, {"sku": "alm-001", "cantidad": 2}], "repetido"),
])
def test_renglones_remito_rechaza(entrada: object, mensaje: str) -> None:
    with pytest.raises(ErrorValidacion, match=mensaje):
        v.renglones_remito(entrada)
