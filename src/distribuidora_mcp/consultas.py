"""Herramientas de solo lectura.

Todas las consultas son fijas y parametrizadas: los valores del usuario viajan
siempre como parámetros `?`, nunca concatenados al SQL. Todas tienen LIMIT.
"""

from __future__ import annotations

import unicodedata
from pathlib import Path
from typing import Any

from distribuidora_mcp import validacion as v
from distribuidora_mcp.db import conexion_lectura
from distribuidora_mcp.errores import NoEncontrado

# Pedidos que todavía no salieron: su mercadería está comprometida.
ESTADOS_COMPROMETEN_STOCK = ("pendiente", "confirmado", "en_preparacion")
# La compra sugerida lleva lo disponible a este múltiplo del stock mínimo. Con 1
# el producto volvería a quedar bajo el mínimo con la primera venta.
MULTIPLO_REPOSICION = 2


def quitar_acentos(texto: str | None) -> str:
    """'Azúcar' -> 'azucar'. Permite buscar sin acentos ni mayúsculas."""
    if texto is None:
        return ""
    descompuesto = unicodedata.normalize("NFKD", texto)
    return "".join(c for c in descompuesto if not unicodedata.combining(c)).lower()


def _escapar_like(texto: str) -> str:
    return texto.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _pesos(centavos: int | None) -> float:
    return round((centavos or 0) / 100, 2)


def _marcadores(cantidad: int) -> str:
    return ", ".join("?" * cantidad)


class Consultas:
    def __init__(self, ruta_db: Path) -> None:
        self._ruta_db = ruta_db

    def _conectar(self):
        return conexion_lectura(self._ruta_db)

    # ------------------------------------------------------------------ buscar
    def buscar_producto(self, texto: Any) -> dict[str, Any]:
        texto = v.texto_busqueda(texto)
        palabras = quitar_acentos(texto).split()
        # Cada palabra tiene que aparecer en el nombre, el SKU o la categoría.
        condicion = " AND ".join(
            ["sin_acentos(nombre || ' ' || sku || ' ' || categoria) LIKE ? ESCAPE '\\'"] * len(palabras))
        parametros = [f"%{_escapar_like(p)}%" for p in palabras]
        sql = (
            "SELECT sku, nombre, categoria, unidad, precio_centavos, stock, stock_minimo "
            f"FROM productos WHERE {condicion} ORDER BY nombre, sku LIMIT ?"
        )
        with self._conectar() as conexion:
            conexion.create_function("sin_acentos", 1, quitar_acentos, deterministic=True)
            filas = conexion.execute(sql, [*parametros, v.MAX_RESULTADOS_BUSQUEDA + 1]).fetchall()

        truncado = len(filas) > v.MAX_RESULTADOS_BUSQUEDA
        filas = filas[: v.MAX_RESULTADOS_BUSQUEDA]
        return {
            "texto": texto,
            "cantidad": len(filas),
            "truncado": truncado,
            "aviso": (f"Hay más de {v.MAX_RESULTADOS_BUSQUEDA} coincidencias; refiná la búsqueda."
                      if truncado else None),
            "productos": [
                {
                    "sku": f["sku"],
                    "nombre": f["nombre"],
                    "categoria": f["categoria"],
                    "unidad": f["unidad"],
                    "precio": _pesos(f["precio_centavos"]),
                    "stock": f["stock"],
                    "bajo_minimo": f["stock"] < f["stock_minimo"],
                }
                for f in filas
            ],
        }

    # ------------------------------------------------------------------- stock
    def stock_producto(self, sku: Any) -> dict[str, Any]:
        sku = v.sku(sku)
        with self._conectar() as conexion:
            producto = conexion.execute(
                "SELECT sku, nombre, categoria, unidad, precio_centavos, stock, stock_minimo "
                "FROM productos WHERE sku = ? LIMIT 1", (sku,)).fetchone()
            if producto is None:
                raise NoEncontrado(f"No existe el SKU {sku}. Probá con buscar_producto.")
            comprometido = conexion.execute(
                "SELECT COALESCE(SUM(i.cantidad), 0) FROM pedido_items i "
                "JOIN pedidos p ON p.id = i.pedido_id "
                f"WHERE i.sku = ? AND p.estado IN ({_marcadores(len(ESTADOS_COMPROMETEN_STOCK))}) LIMIT 1",
                (sku, *ESTADOS_COMPROMETEN_STOCK)).fetchone()[0]
            ultimo = conexion.execute(
                "SELECT id AS movimiento_id, fecha, cantidad, motivo FROM movimientos_stock WHERE sku = ? "
                "ORDER BY id DESC LIMIT 1", (sku,)).fetchone()

        stock = producto["stock"]
        return {
            "sku": producto["sku"],
            "nombre": producto["nombre"],
            "categoria": producto["categoria"],
            "unidad": producto["unidad"],
            "precio": _pesos(producto["precio_centavos"]),
            "stock": stock,
            "stock_minimo": producto["stock_minimo"],
            "bajo_minimo": stock < producto["stock_minimo"],
            "comprometido_en_pedidos": comprometido,
            "disponible": stock - comprometido,
            "ultimo_ajuste": dict(ultimo) if ultimo else None,
        }

    # -------------------------------------------------------------- reposición
    def productos_a_reponer(self, limite: Any = v.LIMITE_REPOSICION_POR_DEFECTO) -> dict[str, Any]:
        """Productos cuyo disponible (stock menos lo comprometido) no llega al mínimo.

        Primero los más urgentes: los que menos cubren de su propio mínimo.
        """
        limite = v.limite(limite)
        with self._conectar() as conexion:
            filas = conexion.execute(
                "SELECT *, COUNT(*) OVER () AS total FROM ("
                "  SELECT pr.sku, pr.nombre, pr.categoria, pr.unidad, pr.stock, pr.stock_minimo, "
                "         COALESCE(c.unidades, 0) AS comprometido, "
                "         pr.stock - COALESCE(c.unidades, 0) AS disponible "
                "  FROM productos pr LEFT JOIN ("
                "    SELECT i.sku, SUM(i.cantidad) AS unidades FROM pedido_items i "
                "    JOIN pedidos p ON p.id = i.pedido_id "
                f"    WHERE p.estado IN ({_marcadores(len(ESTADOS_COMPROMETEN_STOCK))}) GROUP BY i.sku"
                "  ) c ON c.sku = pr.sku"
                ") WHERE disponible < stock_minimo "
                "ORDER BY disponible * 1.0 / MAX(stock_minimo, 1), sku LIMIT ?",
                (*ESTADOS_COMPROMETEN_STOCK, limite)).fetchall()

        return {
            "criterio": (
                "Productos con disponible (stock menos lo comprometido en pedidos sin enviar) por debajo "
                f"del stock mínimo. La cantidad sugerida lleva el disponible a {MULTIPLO_REPOSICION} veces "
                "el mínimo. No tiene en cuenta compras a proveedores que ya estén en camino."),
            "total_a_reponer": filas[0]["total"] if filas else 0,
            "mostrados": len(filas),
            "limite": limite,
            "productos": [
                {
                    "sku": f["sku"],
                    "nombre": f["nombre"],
                    "categoria": f["categoria"],
                    "unidad": f["unidad"],
                    "stock": f["stock"],
                    "comprometido_en_pedidos": f["comprometido"],
                    "disponible": f["disponible"],
                    "stock_minimo": f["stock_minimo"],
                    "cantidad_sugerida": MULTIPLO_REPOSICION * f["stock_minimo"] - f["disponible"],
                }
                for f in filas
            ],
        }

    # ----------------------------------------------------------------- pedidos
    def pedidos_por_estado(self, estado: Any, limite: Any = v.LIMITE_PEDIDOS_POR_DEFECTO) -> dict[str, Any]:
        estado = v.estado_pedido(estado)
        limite = v.limite(limite)
        with self._conectar() as conexion:
            total = conexion.execute(
                "SELECT COUNT(*) FROM pedidos WHERE estado = ? LIMIT 1", (estado,)).fetchone()[0]
            filas = conexion.execute(
                "SELECT p.id, p.fecha, c.nombre AS cliente, c.ciudad, "
                "       COUNT(i.sku) AS items, SUM(i.cantidad * i.precio_centavos) AS total_centavos "
                "FROM pedidos p "
                "JOIN clientes c ON c.id = p.cliente_id "
                "JOIN pedido_items i ON i.pedido_id = p.id "
                "WHERE p.estado = ? "
                "GROUP BY p.id ORDER BY p.fecha DESC, p.id DESC LIMIT ?",
                (estado, limite)).fetchall()
        return {
            "estado": estado,
            "total_en_estado": total,
            "mostrados": len(filas),
            "limite": limite,
            "pedidos": [
                {
                    "id": f["id"],
                    "fecha": f["fecha"],
                    "cliente": f["cliente"],
                    "ciudad": f["ciudad"],
                    "items": f["items"],
                    "total": _pesos(f["total_centavos"]),
                }
                for f in filas
            ],
        }

    # ------------------------------------------------------------------ ventas
    def ventas_por_periodo(self, desde: Any, hasta: Any) -> dict[str, Any]:
        inicio, fin = v.periodo(desde, hasta)
        uniones = (
            "FROM pedido_items i "
            "JOIN pedidos p ON p.id = i.pedido_id "
            "JOIN productos pr ON pr.sku = i.sku "
        )
        filtro = f"WHERE p.fecha BETWEEN ? AND ? AND p.estado IN ({_marcadores(len(v.ESTADOS_VENTA))}) "
        parametros = (inicio.isoformat(), fin.isoformat(), *v.ESTADOS_VENTA)
        with self._conectar() as conexion:
            totales = conexion.execute(
                "SELECT COUNT(DISTINCT p.id) AS pedidos, COALESCE(SUM(i.cantidad), 0) AS unidades, "
                "       COALESCE(SUM(i.cantidad * i.precio_centavos), 0) AS importe, "
                "       COUNT(DISTINCT i.sku) AS productos "
                + uniones + filtro + "LIMIT 1", parametros).fetchone()
            filas = conexion.execute(
                "SELECT i.sku, pr.nombre, SUM(i.cantidad) AS unidades, "
                "       SUM(i.cantidad * i.precio_centavos) AS importe, COUNT(DISTINCT p.id) AS pedidos "
                + uniones + filtro
                + "GROUP BY i.sku ORDER BY importe DESC, i.sku LIMIT ?",
                (*parametros, v.MAX_FILAS_VENTAS + 1)).fetchall()

        truncado = len(filas) > v.MAX_FILAS_VENTAS
        filas = filas[: v.MAX_FILAS_VENTAS]
        return {
            "desde": inicio.isoformat(),
            "hasta": fin.isoformat(),
            "estados_incluidos": list(v.ESTADOS_VENTA),
            "totales": {
                "pedidos": totales["pedidos"],
                "productos_distintos": totales["productos"],
                "unidades": totales["unidades"],
                "importe": _pesos(totales["importe"]),
            },
            "truncado": truncado,
            "por_producto": [
                {
                    "sku": f["sku"],
                    "nombre": f["nombre"],
                    "unidades": f["unidades"],
                    "importe": _pesos(f["importe"]),
                    "pedidos": f["pedidos"],
                }
                for f in filas
            ],
        }
