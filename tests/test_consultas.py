from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from distribuidora_mcp.consultas import Consultas, quitar_acentos
from distribuidora_mcp.db import BaseNoEncontrada, conexion_lectura
from distribuidora_mcp.errores import ErrorValidacion, NoEncontrado


@pytest.fixture
def consultas(ruta_db: Path) -> Consultas:
    return Consultas(ruta_db)


# --------------------------------------------------------------- buscar_producto
def test_buscar_ignora_mayusculas_y_acentos(consultas: Consultas) -> None:
    resultado = consultas.buscar_producto("AZUCAR")
    assert [p["sku"] for p in resultado["productos"]] == ["ALM-009"]
    assert resultado["productos"][0]["nombre"] == "Azúcar común 1 kg"


def test_buscar_exige_todas_las_palabras(consultas: Consultas) -> None:
    nombres = [p["nombre"] for p in consultas.buscar_producto("queso rallado")["productos"]]
    assert nombres == ["Queso rallado 150 g"]


def test_buscar_por_sku_y_categoria(consultas: Consultas) -> None:
    assert consultas.buscar_producto("lac-004")["productos"][0]["sku"] == "LAC-004"
    assert consultas.buscar_producto("lácteos")["cantidad"] == 8


def test_buscar_corta_en_20_resultados_y_avisa(consultas: Consultas) -> None:
    resultado = consultas.buscar_producto("almacén")  # hay 24 productos de Almacén
    assert resultado["cantidad"] == 20
    assert resultado["truncado"] is True
    assert "refiná" in resultado["aviso"]


def test_buscar_trata_comodines_como_texto(consultas: Consultas) -> None:
    # Sin escape, '%' y '_' coincidirían con todo.
    assert consultas.buscar_producto("%%")["cantidad"] == 0
    assert consultas.buscar_producto("__")["cantidad"] == 0


def test_buscar_inyeccion_no_rompe_nada(consultas: Consultas, ruta_db: Path) -> None:
    assert consultas.buscar_producto("'; DROP TABLE productos; --")["cantidad"] == 0
    with sqlite3.connect(ruta_db) as conexion:
        assert conexion.execute("SELECT COUNT(*) FROM productos").fetchone()[0] == 60


def test_buscar_valida_el_texto(consultas: Consultas) -> None:
    with pytest.raises(ErrorValidacion):
        consultas.buscar_producto("a")


def test_quitar_acentos() -> None:
    assert quitar_acentos("Fécula de MAÍZ") == "fecula de maiz"
    assert quitar_acentos(None) == ""


# ---------------------------------------------------------------- stock_producto
def test_stock_producto_devuelve_stock_y_comprometido(consultas: Consultas, ruta_db: Path) -> None:
    resultado = consultas.stock_producto("alm-001")
    assert resultado["sku"] == "ALM-001"
    assert resultado["stock"] == 420
    assert resultado["stock_minimo"] == 100
    assert resultado["bajo_minimo"] is False

    with sqlite3.connect(ruta_db) as conexion:
        esperado = conexion.execute(
            "SELECT COALESCE(SUM(i.cantidad), 0) FROM pedido_items i JOIN pedidos p ON p.id = i.pedido_id "
            "WHERE i.sku = 'ALM-001' AND p.estado IN ('pendiente', 'confirmado', 'en_preparacion')"
        ).fetchone()[0]
    assert resultado["comprometido_en_pedidos"] == esperado
    assert resultado["disponible"] == 420 - esperado
    assert resultado["ultimo_ajuste"] is None


def test_stock_producto_marca_bajo_minimo(consultas: Consultas) -> None:
    resultado = consultas.stock_producto("ALM-012")  # stock 0, mínimo 80
    assert resultado["stock"] == 0
    assert resultado["bajo_minimo"] is True


def test_stock_producto_inexistente(consultas: Consultas) -> None:
    with pytest.raises(NoEncontrado, match="buscar_producto"):
        consultas.stock_producto("XYZ-999")


# ----------------------------------------------------------- productos_a_reponer
def test_reponer_descuenta_lo_comprometido_y_ordena_por_urgencia(consultas: Consultas) -> None:
    resultado = consultas.productos_a_reponer()
    assert [p["sku"] for p in resultado["productos"]] == [
        "LAC-007", "ALM-012", "ALM-019", "CON-006", "ALM-015", "BEB-006", "ALM-006", "ALM-002", "PAN-004"]
    assert resultado["total_a_reponer"] == resultado["mostrados"] == 9

    por_sku = {p["sku"]: p for p in resultado["productos"]}
    # Hay 95 y el mínimo es 50, pero 72 ya son de pedidos: quedan 23.
    cafe = por_sku["ALM-015"]
    assert (cafe["stock"], cafe["comprometido_en_pedidos"], cafe["disponible"]) == (95, 72, 23)
    assert cafe["cantidad_sugerida"] == 77  # 23 + 77 = 100, el doble del mínimo
    # Sin stock y con 24 unidades pedidas: la sugerencia también cubre esos pedidos.
    crema = por_sku["LAC-007"]
    assert (crema["disponible"], crema["cantidad_sugerida"]) == (-24, 104)


def test_reponer_coincide_con_stock_producto(consultas: Consultas, ruta_db: Path) -> None:
    """Revisa los 60 productos: ni falta ni sobra ninguno, y los números son los mismos."""
    with sqlite3.connect(ruta_db) as conexion:
        skus = [f[0] for f in conexion.execute("SELECT sku FROM productos")]
    detalle = {sku: consultas.stock_producto(sku) for sku in skus}
    esperado = {sku for sku, d in detalle.items() if d["disponible"] < d["stock_minimo"]}

    productos = consultas.productos_a_reponer(100)["productos"]
    assert {p["sku"] for p in productos} == esperado
    for p in productos:
        for campo in ("stock", "stock_minimo", "comprometido_en_pedidos", "disponible"):
            assert p[campo] == detalle[p["sku"]][campo]


def test_reponer_en_el_minimo_justo_no_aparece(consultas: Consultas, ruta_db: Path) -> None:
    with sqlite3.connect(ruta_db) as conexion:
        conexion.execute("UPDATE productos SET stock = stock_minimo WHERE sku = 'ALM-012'")
    assert "ALM-012" not in [p["sku"] for p in consultas.productos_a_reponer()["productos"]]


def test_reponer_limite_informa_el_total(consultas: Consultas) -> None:
    resultado = consultas.productos_a_reponer(2)
    assert [p["sku"] for p in resultado["productos"]] == ["LAC-007", "ALM-012"]
    assert (resultado["mostrados"], resultado["total_a_reponer"]) == (2, 9)


def test_reponer_sin_faltantes(consultas: Consultas, ruta_db: Path) -> None:
    with sqlite3.connect(ruta_db) as conexion:
        conexion.execute("UPDATE productos SET stock = 100000")
    resultado = consultas.productos_a_reponer()
    assert (resultado["total_a_reponer"], resultado["productos"]) == (0, [])


@pytest.mark.parametrize("limite", [0, -1, 101, "5", True])
def test_reponer_valida_el_limite(consultas: Consultas, limite: object) -> None:
    with pytest.raises(ErrorValidacion):
        consultas.productos_a_reponer(limite)


# ------------------------------------------------------------ pedidos_por_estado
def test_pedidos_por_estado_ordenados_y_limitados(consultas: Consultas, ruta_db: Path) -> None:
    resultado = consultas.pedidos_por_estado("entregado", 5)
    assert resultado["mostrados"] == 5
    fechas = [p["fecha"] for p in resultado["pedidos"]]
    assert fechas == sorted(fechas, reverse=True)

    with sqlite3.connect(ruta_db) as conexion:
        total = conexion.execute("SELECT COUNT(*) FROM pedidos WHERE estado = 'entregado'").fetchone()[0]
        primero = resultado["pedidos"][0]
        importe = conexion.execute(
            "SELECT SUM(cantidad * precio_centavos) FROM pedido_items WHERE pedido_id = ?",
            (primero["id"],)).fetchone()[0]
    assert resultado["total_en_estado"] == total
    assert primero["total"] == round(importe / 100, 2)


def test_pedidos_por_estado_limite_por_defecto(consultas: Consultas) -> None:
    assert consultas.pedidos_por_estado("entregado")["limite"] == 20


@pytest.mark.parametrize("estado, limite", [("perdido", 5), ("pendiente", 0), ("pendiente", -1), ("pendiente", 101)])
def test_pedidos_por_estado_valida(consultas: Consultas, estado: str, limite: int) -> None:
    with pytest.raises(ErrorValidacion):
        consultas.pedidos_por_estado(estado, limite)


# ------------------------------------------------------------ ventas_por_periodo
def test_ventas_por_periodo_coincide_con_un_calculo_independiente(consultas: Consultas, ruta_db: Path) -> None:
    resultado = consultas.ventas_por_periodo("2026-04-01", "2026-04-30")

    with sqlite3.connect(ruta_db) as conexion:
        esperado = dict(conexion.execute(
            "SELECT i.sku, SUM(i.cantidad) FROM pedido_items i JOIN pedidos p ON p.id = i.pedido_id "
            "WHERE p.fecha >= '2026-04-01' AND p.fecha <= '2026-04-30' "
            "AND p.estado NOT IN ('pendiente', 'cancelado') GROUP BY i.sku").fetchall())

    assert {f["sku"]: f["unidades"] for f in resultado["por_producto"]} == esperado
    assert resultado["totales"]["unidades"] == sum(esperado.values())
    importes = [f["importe"] for f in resultado["por_producto"]]
    assert importes == sorted(importes, reverse=True)
    assert resultado["estados_incluidos"] == ["confirmado", "en_preparacion", "enviado", "entregado"]


def test_ventas_excluye_pendientes_y_cancelados(consultas: Consultas, ruta_db: Path) -> None:
    # Las últimas dos semanas tienen pedidos pendientes y cancelados: no deben sumar.
    with sqlite3.connect(ruta_db) as conexion:
        pendientes = conexion.execute(
            "SELECT COUNT(*) FROM pedidos WHERE fecha >= '2026-06-17' AND estado IN ('pendiente', 'cancelado')"
        ).fetchone()[0]
        validos = conexion.execute(
            "SELECT COUNT(*) FROM pedidos WHERE fecha >= '2026-06-17' AND estado NOT IN ('pendiente', 'cancelado')"
        ).fetchone()[0]
    assert pendientes > 0
    assert consultas.ventas_por_periodo("2026-06-17", "2026-06-30")["totales"]["pedidos"] == validos


def test_ventas_periodo_sin_datos(consultas: Consultas) -> None:
    resultado = consultas.ventas_por_periodo("2020-01-01", "2020-01-31")
    assert resultado["por_producto"] == []
    assert resultado["totales"] == {"pedidos": 0, "productos_distintos": 0, "unidades": 0, "importe": 0.0}


@pytest.mark.parametrize("desde, hasta", [
    ("2026-05-01", "2026-04-01"),
    ("2024-01-01", "2026-01-01"),
    ("ayer", "hoy"),
    ("2026-02-30", "2026-03-01"),
])
def test_ventas_valida_fechas(consultas: Consultas, desde: str, hasta: str) -> None:
    with pytest.raises(ErrorValidacion):
        consultas.ventas_por_periodo(desde, hasta)


# ------------------------------------------------------- conexión de solo lectura
def test_la_conexion_de_lectura_no_puede_escribir(ruta_db: Path) -> None:
    with conexion_lectura(ruta_db) as conexion:
        with pytest.raises(sqlite3.OperationalError):
            conexion.execute("UPDATE productos SET stock = 0")


def test_ruta_con_espacios_y_caracteres_especiales(ruta_db: Path, tmp_path: Path) -> None:
    # La conexión de lectura usa una URI file:...?mode=ro; tiene que funcionar
    # con rutas típicas de Windows como "C:\Mis Documentos\Año 2026\...".
    carpeta = tmp_path / "Mis Documentos" / "Año 2026 #1 & 50%"
    carpeta.mkdir(parents=True)
    destino = carpeta / "distribuidora.db"
    destino.write_bytes(ruta_db.read_bytes())
    assert Consultas(destino).stock_producto("ALM-001")["stock"] == 420


def test_base_inexistente_da_un_mensaje_claro(tmp_path: Path) -> None:
    with pytest.raises(BaseNoEncontrada, match="crear_base_ejemplo"):
        Consultas(tmp_path / "no-existe.db").stock_producto("ALM-001")
