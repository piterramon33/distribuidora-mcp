"""Validación de todas las entradas que llegan desde las herramientas.

Cada función devuelve el valor normalizado o lanza ErrorValidacion con un
mensaje en castellano que dice qué se esperaba.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from distribuidora_mcp.errores import ErrorValidacion

ESTADOS_PEDIDO = ("pendiente", "confirmado", "en_preparacion", "enviado", "entregado", "cancelado")
# Estados que cuentan como venta: todo menos pendiente y cancelado.
ESTADOS_VENTA = ("confirmado", "en_preparacion", "enviado", "entregado")

MAX_RESULTADOS_BUSQUEDA = 20
LIMITE_PEDIDOS_POR_DEFECTO = 20
MAX_LIMITE_PEDIDOS = 100
MAX_FILAS_VENTAS = 100
LIMITE_REPOSICION_POR_DEFECTO = 20
MAX_DIAS_PERIODO = 366
MAX_CANTIDAD_AJUSTE = 100_000
# Con 20 renglones el resultado de confirmar entra entero en una fila de auditoría.
MAX_RENGLONES_REMITO = 20
MAX_ID = 2**63 - 1  # el entero más grande que acepta SQLite

_PATRON_SKU = re.compile(r"^[A-Z0-9][A-Z0-9-]{2,19}$")
_PATRON_FECHA = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_PATRON_REMITO = re.compile(r"^[A-Z0-9][A-Z0-9-]{0,19}$")
_PATRON_TOKEN = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


def _es_entero(valor: Any) -> bool:
    # bool es subclase de int en Python: True no debería contar como 1.
    return isinstance(valor, int) and not isinstance(valor, bool)


def texto_busqueda(texto: Any) -> str:
    if not isinstance(texto, str):
        raise ErrorValidacion("El texto de búsqueda tiene que ser una cadena.")
    texto = " ".join(texto.split())
    if not 2 <= len(texto) <= 50:
        raise ErrorValidacion("El texto de búsqueda tiene que tener entre 2 y 50 caracteres.")
    return texto


def sku(valor: Any) -> str:
    if not isinstance(valor, str):
        raise ErrorValidacion("El SKU tiene que ser una cadena, por ejemplo 'ALM-001'.")
    valor = valor.strip().upper()
    if not _PATRON_SKU.fullmatch(valor):
        raise ErrorValidacion(
            f"SKU inválido: {valor!r}. Usá letras, números y guiones (3 a 20 caracteres), "
            "por ejemplo 'ALM-001'.")
    return valor


def estado_pedido(valor: Any) -> str:
    if not isinstance(valor, str):
        raise ErrorValidacion("El estado tiene que ser una cadena.")
    normalizado = valor.strip().lower().replace(" ", "_")
    if normalizado not in ESTADOS_PEDIDO:
        raise ErrorValidacion(
            f"Estado inválido: {valor!r}. Estados permitidos: {', '.join(ESTADOS_PEDIDO)}.")
    return normalizado


def limite(valor: Any, *, maximo: int = MAX_LIMITE_PEDIDOS) -> int:
    # En SQLite LIMIT -1 significa "sin límite": por eso exigimos >= 1.
    if not _es_entero(valor) or not 1 <= valor <= maximo:
        raise ErrorValidacion(f"El límite tiene que ser un entero entre 1 y {maximo}.")
    return valor


def fecha(valor: Any, nombre: str) -> date:
    if not isinstance(valor, str) or not _PATRON_FECHA.fullmatch(valor.strip()):
        raise ErrorValidacion(f"'{nombre}' tiene que ser una fecha AAAA-MM-DD, por ejemplo 2026-06-01.")
    try:
        return date.fromisoformat(valor.strip())
    except ValueError:
        raise ErrorValidacion(f"'{nombre}' no es una fecha válida: {valor!r}.") from None


def periodo(desde: Any, hasta: Any) -> tuple[date, date]:
    inicio, fin = fecha(desde, "desde"), fecha(hasta, "hasta")
    if inicio > fin:
        raise ErrorValidacion("'desde' no puede ser posterior a 'hasta'.")
    if (fin - inicio).days + 1 > MAX_DIAS_PERIODO:
        raise ErrorValidacion(f"El período no puede superar {MAX_DIAS_PERIODO} días.")
    return inicio, fin


def cantidad_ajuste(valor: Any) -> int:
    """Diferencia de stock: positiva entra mercadería, negativa sale. Nunca 0."""
    if not _es_entero(valor):
        raise ErrorValidacion("La cantidad tiene que ser un número entero (positivo suma, negativo resta).")
    if valor == 0:
        raise ErrorValidacion("La cantidad no puede ser 0: no habría nada que ajustar.")
    if abs(valor) > MAX_CANTIDAD_AJUSTE:
        raise ErrorValidacion(f"La cantidad no puede superar ±{MAX_CANTIDAD_AJUSTE} unidades por ajuste.")
    return valor


def numero_remito(valor: Any) -> str:
    if not isinstance(valor, str) or not _PATRON_REMITO.fullmatch(valor.strip().upper()):
        raise ErrorValidacion(
            "Número de remito inválido. Usá letras, números y guiones (1 a 20 caracteres), "
            "por ejemplo '4512' o '0001-00004512'.")
    return valor.strip().upper()


def renglones_remito(valor: Any) -> list[tuple[str, int]]:
    """Renglones de un remito como pares (sku, cantidad). Un remito solo ingresa mercadería."""
    if not isinstance(valor, list) or not 1 <= len(valor) <= MAX_RENGLONES_REMITO:
        raise ErrorValidacion(f"El remito tiene que tener entre 1 y {MAX_RENGLONES_REMITO} renglones.")
    renglones: list[tuple[str, int]] = []
    vistos: set[str] = set()
    for numero, renglon in enumerate(valor, start=1):
        if not isinstance(renglon, dict):
            raise ErrorValidacion(f"Renglón {numero}: tiene que indicar 'sku' y 'cantidad'.")
        try:
            codigo = sku(renglon.get("sku"))
            cantidad = cantidad_ajuste(renglon.get("cantidad"))
        except ErrorValidacion as error:
            raise ErrorValidacion(f"Renglón {numero}: {error}") from None
        if cantidad < 0:
            raise ErrorValidacion(
                f"Renglón {numero}: la cantidad de {codigo} tiene que ser positiva, porque un remito "
                "ingresa mercadería. Para una baja usá proponer_ajuste_stock.")
        if codigo in vistos:
            raise ErrorValidacion(
                f"Renglón {numero}: {codigo} está repetido. Revisá el remito y dejá un solo renglón por producto.")
        vistos.add(codigo)
        renglones.append((codigo, cantidad))
    return renglones


def movimiento_id(valor: Any) -> int:
    if not _es_entero(valor) or not 1 <= valor <= MAX_ID:
        raise ErrorValidacion("El número de movimiento tiene que ser un entero mayor que 0.")
    return valor


def motivo(valor: Any) -> str:
    if not isinstance(valor, str):
        raise ErrorValidacion("El motivo tiene que ser una cadena.")
    valor = " ".join(valor.split())
    if not 5 <= len(valor) <= 200:
        raise ErrorValidacion("El motivo tiene que tener entre 5 y 200 caracteres.")
    return valor


def token(valor: Any) -> str:
    if not isinstance(valor, str) or not _PATRON_TOKEN.fullmatch(valor.strip()):
        raise ErrorValidacion("Token con formato inválido. Usá el token exacto que devolvió la propuesta.")
    return valor.strip()
