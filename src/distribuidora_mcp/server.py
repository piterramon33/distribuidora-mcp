"""Servidor MCP de la distribuidora.

Usa `MCPServer` del SDK oficial de MCP para Python (en la versión 1 del SDK
esta clase se llamaba `FastMCP`). Transporte: stdio, que es lo que usan
Claude Desktop y Claude Code para servidores locales.

Importante con stdio: stdout es el canal del protocolo. Nada de print();
todo el logging va a stderr.

Sin `from __future__ import annotations` a propósito: el SDK lee las anotaciones
de las herramientas para encontrar los parámetros `Resolve(...)`, y el resolver
de `confirmar_cambio` es una función local de `crear_servidor`. Con anotaciones
diferidas el SDK no podría resolver ese nombre.
"""

import logging
import sys
from collections.abc import Callable
from typing import Annotated, Any, TypeVar

import anyio.to_thread
from mcp.server.mcpserver import (
    AcceptedElicitation,
    Context,
    Elicit,
    ElicitationResult,
    MCPServer,
    Resolve,
)
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.types import CallToolResult, InputRequiredResult, TextContent, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from distribuidora_mcp import validacion as v
from distribuidora_mcp.auditoria import Auditoria, Reloj, ahora_utc
from distribuidora_mcp.cambios import Cambios
from distribuidora_mcp.config import TTL_TOKEN_SEGUNDOS, VAR_EXIGIR_CUADRO, Config, cargar_config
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


MENSAJE_RECHAZO = (
    "El usuario no aprobó el cambio en el cuadro de confirmación. No se aplicó nada y el token "
    "quedó anulado. No lo vuelvas a intentar salvo que el usuario lo pida."
)
MENSAJE_FALTA_CUADRO = (
    "Este servidor solo aplica cambios aprobados en el cuadro de confirmación, y este cliente no lo "
    "puede mostrar. No se aplicó nada y el token quedó anulado. No lo vuelvas a intentar: avisale al "
    f"usuario. Lo exige la variable {VAR_EXIGIR_CUADRO}, que solo debería cambiar él."
)
SIN_ELICITATION = "cliente_sin_elicitation"

# Cómo se aprobó un cambio aplicado. Va en el resultado de confirmar_cambio y, por
# lo tanto, queda en la auditoría. "solo_token" no afirma que una persona aprobó:
# el cliente no mostró el cuadro y el servidor no tiene forma de saberlo.
APROBADO_EN_CUADRO = "cuadro_de_confirmacion"
APROBADO_SOLO_TOKEN = "solo_token"


class Aprobacion(BaseModel):
    """Lo que el usuario contesta en el cuadro de confirmación (elicitation)."""

    aplicar: bool = Field(default=False, title="Aplicar el cambio",
                          description="Marcá la casilla para aplicar este cambio de stock.")


class RenglonRemito(BaseModel):
    """Un producto del remito, tal como lo ve el modelo en el esquema de la herramienta."""

    model_config = ConfigDict(extra="forbid")

    sku: str = Field(description="Código del producto, por ejemplo ALM-001.")
    cantidad: int = Field(strict=True, description="Unidades que ingresan. Tiene que ser mayor que 0.")


def cliente_soporta_elicitation(ctx: Context) -> bool:
    """Si el cliente declaró la capacidad de elicitation en modo formulario.

    Un `elicitation: {}` sin modos (la forma de las versiones anteriores del
    protocolo) también cuenta como formulario.
    """
    capacidades = ctx.client_capabilities
    elicitation = capacidades.elicitation if capacidades is not None else None
    return elicitation is not None and (elicitation.form is not None or elicitation.url is None)


def _via_de_aprobacion(respuesta: ElicitationResult[Aprobacion]) -> str | None:
    """Cómo se aprobó el cambio, o None si no se aprobó y no hay que aplicarlo."""
    if not isinstance(respuesta, AcceptedElicitation):
        return None  # rechazado o cancelado
    if respuesta.data == SIN_ELICITATION:
        return APROBADO_SOLO_TOKEN
    if isinstance(respuesta.data, Aprobacion) and respuesta.data.aplicar:
        return APROBADO_EN_CUADRO
    return None  # aceptó el formulario sin marcar la casilla


def _instrucciones(escritura: bool, exigir_cuadro: bool) -> str:
    modo = ("ESCRITURA HABILITADA: se pueden ajustar stocks con doble confirmación."
            if escritura else
            "MODO SOLO LECTURA: las herramientas de ajuste de stock van a rechazar la llamada.")
    cuadro = ("confirmar_cambio además le muestra al usuario un cuadro de confirmación, que en este servidor "
              "es obligatorio: si el cliente no lo puede mostrar, el cambio se rechaza. "
              if exigir_cuadro else
              "Si el cliente lo soporta, confirmar_cambio además le muestra al usuario un cuadro de "
              "confirmación. ")
    return (
        "Datos de una distribuidora de alimentos FICTICIA (productos, stock y pedidos inventados). "
        f"{modo} "
        "Para modificar stock: primero proponer_ajuste_stock (un producto) o proponer_remito "
        "(varios productos que entraron juntos), o proponer_deshacer para revertir algo ya aplicado; "
        "mostrale el resumen al usuario, "
        "y llamá a confirmar_cambio solo si el usuario lo aprueba de forma explícita en su mensaje. "
        f"{cuadro}"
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
    if isinstance(resultado, InputRequiredResult):
        return "PENDIENTE: esperando la respuesta del usuario en el cuadro de confirmación"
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
        instructions=_instrucciones(config.escritura_habilitada, config.exigir_cuadro),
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
        que todavía no salieron (pendiente, confirmado, en_preparacion) y lo disponible. Incluye el
        último ajuste con su movimiento_id, que es lo que pide proponer_deshacer."""
        return _ejecutar(consultas.stock_producto, sku)

    @servidor.tool(title="Productos a reponer", annotations=LECTURA)
    def productos_a_reponer(
        limite: Annotated[int, Field(description=f"Cantidad máxima de productos, entre 1 y {v.MAX_LIMITE_PEDIDOS}.")]
        = v.LIMITE_REPOSICION_POR_DEFECTO,
    ) -> dict[str, Any]:
        """Qué hay que comprar: productos cuyo disponible (stock menos lo comprometido en pedidos que
        todavía no salieron) está por debajo del mínimo, del más urgente al menos urgente, con una
        cantidad sugerida de compra. Solo informa: no hace ningún pedido ni cambia el stock."""
        return _ejecutar(consultas.productos_a_reponer, limite)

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

    @servidor.tool(title="Proponer ingreso de remito", annotations=PROPUESTA)
    def proponer_remito(
        numero: Annotated[str, Field(description="Número del remito, por ejemplo '4512' o '0001-00004512'.")],
        renglones: Annotated[list[RenglonRemito], Field(
            description=f"Productos que entraron, entre 1 y {v.MAX_RENGLONES_REMITO}, sin repetir SKU.")],
    ) -> dict[str, Any]:
        """Paso 1 de 2. Prepara el ingreso de un remito con varios productos SIN aplicarlo: devuelve un
        resumen y un solo token que vence en 5 minutos. Al confirmar se cargan todos los renglones o
        ninguno. Si no sabés un SKU, buscalo antes con buscar_producto. Mostrale el resumen completo al
        usuario, incluido el aviso si lo hay, y esperá su aprobación explícita antes de llamar a
        confirmar_cambio."""
        return _ejecutar(cambios.proponer_remito, numero, [r.model_dump() for r in renglones])

    @servidor.tool(title="Proponer deshacer un ajuste", annotations=PROPUESTA)
    def proponer_deshacer(
        movimiento_id: Annotated[int, Field(description=(
            "Número del movimiento a revertir. Lo devuelve confirmar_cambio al aplicarlo y, para el último "
            "de cada producto, stock_producto en ultimo_ajuste."))],
    ) -> dict[str, Any]:
        """Paso 1 de 2. Prepara la reversión de un ajuste cargado por error SIN aplicarla: devuelve un
        resumen y un token que vence en 5 minutos. Si el movimiento vino en un remito, revierte el remito
        entero. No borra nada: al confirmar se agrega el movimiento contrario. Cada movimiento se puede
        deshacer una sola vez. Mostrale el resumen completo al usuario y esperá su aprobación explícita
        antes de llamar a confirmar_cambio."""
        return _ejecutar(cambios.proponer_deshacer, movimiento_id)

    def pedir_aprobacion(token: str, ctx: Context):
        """Resolver de `confirmar_cambio`: corre antes de la herramienta.

        Valida el token sin consumirlo y, si el cliente soporta elicitation, le
        pide la aprobación al usuario con el resumen del cambio. Si no la soporta,
        devuelve un marcador y confirmar_cambio decide: sigue con el flujo de
        siempre (token + permiso del cliente) o, con `exigir_cuadro`, rechaza. Puede correr más de una vez por llamada (en el protocolo
        2026-07-28 la elicitation va en varias rondas), por eso no consume nada.
        """
        propuesta = _ejecutar(cambios.ver_propuesta, token)
        if not cliente_soporta_elicitation(ctx):
            return SIN_ELICITATION
        return Elicit(
            f"¿Aplicar este cambio de stock?\n\n{propuesta.resumen()}\n\n"
            "Si no lo aprobás, no se modifica nada.",
            Aprobacion,
        )

    @servidor.tool(title="Confirmar cambio", annotations=CONFIRMACION)
    def confirmar_cambio(
        token: Annotated[str, Field(description="El token exacto que devolvió la propuesta (proponer_...).")],
        aprobacion: Annotated[ElicitationResult[Aprobacion], Resolve(pedir_aprobacion)],
    ) -> dict[str, Any]:
        """Paso 2 de 2. Aplica el cambio propuesto (ajuste, remito o reversión) y lo registra. Usalo SOLO si el usuario aprobó el
        resumen de forma explícita en la conversación. Si el cliente lo soporta, el servidor además le
        muestra al usuario un cuadro de confirmación y solo aplica el cambio si lo acepta. El token
        sirve una sola vez."""
        via = _via_de_aprobacion(aprobacion)
        if via is None:
            cambios.descartar(token)
            raise ToolError(MENSAJE_RECHAZO)
        if config.exigir_cuadro and via != APROBADO_EN_CUADRO:
            cambios.descartar(token)
            raise ToolError(MENSAJE_FALTA_CUADRO)
        # Va primero para que quede en la auditoría aunque el resultado se recorte.
        return {"aprobacion": via, **_ejecutar(cambios.confirmar_cambio, token)}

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
    if config.exigir_cuadro:
        modo += ", cuadro de confirmación obligatorio"
    logger.info("Distribuidora MCP: base %s, %s, token de %ss", config.ruta_db, modo, TTL_TOKEN_SEGUNDOS)
    crear_servidor(config).run()


if __name__ == "__main__":
    main()
