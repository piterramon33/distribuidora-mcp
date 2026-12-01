"""Servidor MCP de la distribuidora.

Usa `MCPServer` del SDK oficial de MCP para Python (en la versión 1 del SDK
esta clase se llamaba `FastMCP`). Transporte: stdio, que es lo que usan
Claude Desktop y Claude Code para servidores locales.

Importante con stdio: stdout es el canal del protocolo. Nada de print();
todo el logging va a stderr.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable
from typing import Annotated, Any, TypeVar

import anyio.to_thread
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field

from distribuidora_mcp import validacion as v
from distribuidora_mcp.auditoria import Auditoria, Reloj, ahora_utc
from distribuidora_mcp.cambios import Cambios
from distribuidora_mcp.config import TTL_TOKEN_SEGUNDOS, Config, cargar_config
from distribuidora_mcp.consultas import Consultas
from distribuidora_mcp.db import BaseNoEncontrada, verificar_base
from distribuidora_mcp.errores import ErrorDeNegocio

logger = logging.getLogger("distribuidora_mcp")

T = TypeVar("T")

LECTURA = ToolAnnotations(read_only_hint=True, open_world_hint=False)
PROPUESTA = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False,
                            open_world_hint=False)
CONFIRMACION = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False,
                               open_world_hint=False)


def _instrucciones(escritura: bool) -> str:
    modo = ("ESCRITURA HABILITADA: se pueden ajustar stocks con doble confirmación."
            if escritura else
            "MODO SOLO LECTURA: las herramientas de ajuste de stock van a rechazar la llamada.")
    return (
        "Datos de una distribuidora de alimentos FICTICIA (productos, stock y pedidos inventados). "
        f"{modo} "
        "Para modificar stock: primero proponer_ajuste_stock, mostrale el resumen al usuario, "
        "y llamá a confirmar_cambio solo si el usuario lo aprueba de forma explícita en su mensaje. "
        "Nunca confirmes por tu cuenta. Importes en pesos argentinos; fechas AAAA-MM-DD."
    )


class ServidorAuditado(MCPServer):
    """MCPServer que registra en auditoría cada llamada a herramienta.

    Se engancha en `call_tool`, el punto por el que pasan todas las llamadas,
    así quedan registradas también las que fallan antes de llegar a la función
    (argumentos con tipo incorrecto, herramienta inexistente).
    """

    def __init__(self, *args: Any, auditoria: Auditoria, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._auditoria = auditoria

    async def _registrar(self, nombre: str, argumentos: dict[str, Any], resultado: str, ok: bool) -> None:
        await anyio.to_thread.run_sync(self._auditoria.registrar, nombre, argumentos, resultado, ok)

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Context | None = None):
        try:
            resultado = await super().call_tool(name, arguments, context)
        except Exception as error:
            # En los errores inesperados el mensaje al cliente es genérico;
            # en la auditoría guardamos la causa real.
            causa = error.__cause__ if isinstance(error, UnexpectedToolError) and error.__cause__ else error
            await self._registrar(name, arguments, f"ERROR {type(causa).__name__}: {causa}", ok=False)
            raise
        await self._registrar(name, arguments, _texto(resultado), ok=not getattr(resultado, "is_error", False))
        return resultado


def _texto(resultado: Any) -> str:
    if isinstance(resultado, CallToolResult):
        return "\n".join(c.text for c in resultado.content if isinstance(c, TextContent))
    return str(resultado)


def _ejecutar(funcion: Callable[..., T], *args: Any) -> T:
    """Traduce los errores de negocio a ToolError: el modelo recibe el mensaje
    en castellano y el servidor no los trata como fallas del programa."""
    try:
        return funcion(*args)
    except (ErrorDeNegocio, BaseNoEncontrada) as error:
        raise ToolError(str(error)) from error


def crear_servidor(config: Config | None = None, *, reloj: Reloj = ahora_utc) -> ServidorAuditado:
    config = config or cargar_config()
    consultas = Consultas(config.ruta_db)
    cambios = Cambios(config.ruta_db, escritura_habilitada=config.escritura_habilitada,
                      ttl_segundos=config.ttl_token_segundos, reloj=reloj)
    servidor = ServidorAuditado(
        "distribuidora",
        instructions=_instrucciones(config.escritura_habilitada),
        auditoria=Auditoria(config.ruta_db, reloj=reloj),
    )

    # ------------------------------------------------------------ solo lectura
    @servidor.tool(title="Buscar producto", annotations=LECTURA)
    def buscar_producto(
        texto: Annotated[str, Field(description="Parte del nombre, SKU o categoría. No distingue acentos ni mayúsculas.")],
    ) -> dict[str, Any]:
        """Busca productos por nombre, SKU o categoría. Devuelve hasta 20 resultados con precio y stock."""
        return _ejecutar(consultas.buscar_producto, texto)

    @servidor.tool(title="Stock de un producto", annotations=LECTURA)
    def stock_producto(
        sku: Annotated[str, Field(description="Código del producto, por ejemplo ALM-001.")],
    ) -> dict[str, Any]:
        """Stock actual de un producto: unidades en depósito, mínimo, lo comprometido en pedidos
        que todavía no salieron (pendiente, confirmado, en_preparacion) y lo disponible."""
        return _ejecutar(consultas.stock_producto, sku)

    @servidor.tool(title="Pedidos por estado", annotations=LECTURA)
    def pedidos_por_estado(
        estado: Annotated[str, Field(description=f"Uno de: {', '.join(v.ESTADOS_PEDIDO)}.")],
        limite: Annotated[int, Field(description=f"Cantidad máxima de pedidos, entre 1 y {v.MAX_LIMITE_PEDIDOS}.")]
        = v.LIMITE_PEDIDOS_POR_DEFECTO,
    ) -> dict[str, Any]:
        """Lista los pedidos en un estado, del más reciente al más antiguo, con cliente y total."""
        return _ejecutar(consultas.pedidos_por_estado, estado, limite)

    @servidor.tool(title="Ventas por período", annotations=LECTURA)
    def ventas_por_periodo(
        desde: Annotated[str, Field(description="Fecha inicial incluida, AAAA-MM-DD.")],
        hasta: Annotated[str, Field(description="Fecha final incluida, AAAA-MM-DD. Máximo 366 días de período.")],
    ) -> dict[str, Any]:
        """Ventas agrupadas por producto entre dos fechas (unidades, importe y pedidos), ordenadas por
        importe. Cuentan como venta los pedidos confirmados, en preparación, enviados y entregados."""
        return _ejecutar(consultas.ventas_por_periodo, desde, hasta)

    # ---------------------------------------------- escritura en dos pasos
    @servidor.tool(title="Proponer ajuste de stock", annotations=PROPUESTA)
    def proponer_ajuste_stock(
        sku: Annotated[str, Field(description="Código del producto, por ejemplo ALM-001.")],
        cantidad: Annotated[int, Field(description="Diferencia de stock: positiva entra mercadería, negativa sale. No puede ser 0.")],
        motivo: Annotated[str, Field(description="Por qué se ajusta (5 a 200 caracteres), por ejemplo 'Ingreso remito 1234'.")],
    ) -> dict[str, Any]:
        """Paso 1 de 2. Prepara un ajuste de stock SIN aplicarlo: devuelve un resumen y un token que
        vence en 5 minutos. Mostrale el resumen al usuario y esperá su aprobación explícita antes de
        llamar a confirmar_cambio."""
        return _ejecutar(cambios.proponer_ajuste_stock, sku, cantidad, motivo)

    @servidor.tool(title="Confirmar cambio", annotations=CONFIRMACION)
    def confirmar_cambio(
        token: Annotated[str, Field(description="El token exacto que devolvió proponer_ajuste_stock.")],
    ) -> dict[str, Any]:
        """Paso 2 de 2. Aplica el ajuste propuesto y lo registra. Usalo SOLO si el usuario aprobó el
        resumen de forma explícita en la conversación. El token sirve una sola vez."""
        return _ejecutar(cambios.confirmar_cambio, token)

    return servidor


def main() -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    config = cargar_config()
    try:
        verificar_base(config.ruta_db)
    except BaseNoEncontrada as error:
        logger.error("%s", error)
        raise SystemExit(1) from None

    modo = "escritura habilitada" if config.escritura_habilitada else "solo lectura"
    logger.info("Distribuidora MCP: base %s, %s, token de %ss", config.ruta_db, modo, TTL_TOKEN_SEGUNDOS)
    crear_servidor(config).run()


if __name__ == "__main__":
    main()
