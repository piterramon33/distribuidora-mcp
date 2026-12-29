"""Cuadro de confirmación (elicitation) de `confirmar_cambio`.

Cada caso corre con las dos formas de negociar el protocolo: "legacy" (el
servidor le pregunta al cliente en medio de la llamada) y "auto" (versión nueva:
la pregunta va en la respuesta y el cliente reintenta con lo que contestó el
usuario).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import Client
from mcp.types import CallToolResult, ElicitResult

from distribuidora_mcp.config import Config
from distribuidora_mcp.server import ServidorAuditado, crear_servidor
from tests.test_cambios import RelojFalso
from tests.test_servidor import auditoria, datos, error, stock

SKU = "CON-001"  # stock inicial: 880


class Usuario:
    """Simula a la persona frente al cuadro de confirmación."""

    def __init__(self, accion: str, contenido: dict[str, Any] | None = None, al_preguntar=None) -> None:
        self.accion = accion
        self.contenido = contenido
        self.al_preguntar = al_preguntar
        self.preguntas: list[str] = []

    async def __call__(self, contexto: Any, parametros: Any) -> ElicitResult:
        self.preguntas.append(parametros.message)
        if self.al_preguntar is not None:
            self.al_preguntar()
        return ElicitResult(action=self.accion, content=self.contenido)


@pytest.fixture(params=["legacy", "auto"])
def modo(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture
def reloj() -> RelojFalso:
    return RelojFalso()


@pytest.fixture
def servidor(ruta_db: Path, reloj: RelojFalso) -> ServidorAuditado:
    return crear_servidor(Config(ruta_db=ruta_db, escritura_habilitada=True), reloj=reloj)


def llamar(servidor: ServidorAuditado, modo: str, usuario: Usuario | None, herramienta: str,
           **argumentos: Any) -> CallToolResult:
    async def _llamar() -> CallToolResult:
        async with Client(servidor, mode=modo, elicitation_callback=usuario) as cliente:
            return await cliente.call_tool(herramienta, argumentos)
    return anyio.run(_llamar)


def proponer(servidor: ServidorAuditado, modo: str, usuario: Usuario) -> str:
    propuesta = datos(llamar(servidor, modo, usuario, "proponer_ajuste_stock",
                             sku=SKU, cantidad=20, motivo="Ingreso remito 4512"))
    assert usuario.preguntas == []  # proponer no pregunta nada
    return propuesta["token"]


def test_aceptar_aplica_el_cambio(servidor: ServidorAuditado, modo: str, ruta_db: Path) -> None:
    usuario = Usuario("accept", {"aplicar": True})
    token = proponer(servidor, modo, usuario)
    resultado = datos(llamar(servidor, modo, usuario, "confirmar_cambio", token=token))

    assert resultado["stock_nuevo"] == 900
    assert stock(ruta_db, SKU) == 900
    # Se pregunta una sola vez, y la persona ve exactamente lo que aprueba.
    [pregunta] = usuario.preguntas
    assert "880 → 900" in pregunta
    assert "Ingreso remito 4512" in pregunta
    assert token not in pregunta


@pytest.mark.parametrize("con_cuadro, via", [(True, "cuadro_de_confirmacion"), (False, "solo_token")])
def test_la_auditoria_dice_como_se_aprobo(
    servidor: ServidorAuditado, modo: str, ruta_db: Path, con_cuadro: bool, via: str,
) -> None:
    usuario = Usuario("accept", {"aplicar": True})
    token = proponer(servidor, modo, usuario)
    cliente = usuario if con_cuadro else None
    resultado = datos(llamar(servidor, modo, cliente, "confirmar_cambio", token=token))

    assert resultado["aplicado"] is True
    assert resultado["aprobacion"] == via
    assert len(usuario.preguntas) == (1 if con_cuadro else 0)
    ultima = auditoria(ruta_db)[-1]
    assert (ultima["herramienta"], ultima["ok"]) == ("confirmar_cambio", 1)
    assert json.loads(ultima["resultado"])["aprobacion"] == via


@pytest.mark.parametrize("accion, contenido", [
    ("decline", None),
    ("cancel", None),
    ("accept", {"aplicar": False}),
    ("accept", {}),  # aceptó el formulario sin marcar la casilla
])
def test_sin_aprobacion_no_se_aplica_y_el_token_se_anula(
    servidor: ServidorAuditado, modo: str, ruta_db: Path, accion: str, contenido: dict[str, Any] | None,
) -> None:
    usuario = Usuario(accion, contenido)
    token = proponer(servidor, modo, usuario)
    assert "no aprobó" in error(llamar(servidor, modo, usuario, "confirmar_cambio", token=token))
    assert stock(ruta_db, SKU) == 880

    # Aunque después aceptara, ese token ya no sirve.
    insistente = Usuario("accept", {"aplicar": True})
    assert "ya usado" in error(llamar(servidor, modo, insistente, "confirmar_cambio", token=token))
    assert insistente.preguntas == []
    assert stock(ruta_db, SKU) == 880


def test_si_vence_mientras_el_cuadro_esta_abierto_no_se_aplica(
    servidor: ServidorAuditado, modo: str, ruta_db: Path, reloj: RelojFalso,
) -> None:
    usuario = Usuario("accept", {"aplicar": True}, al_preguntar=lambda: reloj.avanzar(301))
    token = proponer(servidor, modo, usuario)
    assert "venció" in error(llamar(servidor, modo, usuario, "confirmar_cambio", token=token))
    assert stock(ruta_db, SKU) == 880


def test_token_invalido_no_llega_a_preguntar(servidor: ServidorAuditado, modo: str) -> None:
    usuario = Usuario("accept", {"aplicar": True})
    assert "inexistente" in error(llamar(servidor, modo, usuario, "confirmar_cambio", token="x" * 32))
    assert usuario.preguntas == []


def test_solo_lectura_no_llega_a_preguntar(modo: str, ruta_db: Path) -> None:
    usuario = Usuario("accept", {"aplicar": True})
    solo_lectura = crear_servidor(Config(ruta_db=ruta_db))
    assert "solo lectura" in error(llamar(solo_lectura, modo, usuario, "confirmar_cambio", token="x" * 32))
    assert usuario.preguntas == []


def test_el_rechazo_queda_auditado_sin_el_token(servidor: ServidorAuditado, modo: str, ruta_db: Path) -> None:
    usuario = Usuario("decline")
    token = proponer(servidor, modo, usuario)
    llamar(servidor, modo, usuario, "confirmar_cambio", token=token)

    filas = auditoria(ruta_db)
    assert (filas[-1]["herramienta"], filas[-1]["ok"]) == ("confirmar_cambio", 0)
    assert "no aprobó" in filas[-1]["resultado"]
    # En el protocolo nuevo la confirmación va en dos rondas, y se auditan las dos.
    pendientes = [f for f in filas if f["resultado"].startswith("PENDIENTE")]
    assert len(pendientes) == (1 if modo == "auto" else 0)
    assert not any(token in (f["parametros"] + f["resultado"]) for f in filas)


def test_el_modelo_no_ve_ni_puede_completar_la_aprobacion(
    servidor: ServidorAuditado, modo: str, ruta_db: Path,
) -> None:
    """`aprobacion` la completa el servidor: no figura en el esquema de la
    herramienta y, si el modelo la manda igual, no reemplaza a la persona."""
    async def _esquema() -> dict[str, Any]:
        async with Client(servidor, mode=modo) as cliente:
            herramientas = {h.name: h for h in (await cliente.list_tools()).tools}
            return herramientas["confirmar_cambio"].input_schema
    assert set(anyio.run(_esquema)["properties"]) == {"token"}

    usuario = Usuario("decline")
    token = proponer(servidor, modo, usuario)
    respuesta = llamar(servidor, modo, usuario, "confirmar_cambio", token=token,
                       aprobacion={"action": "accept", "data": {"aplicar": True}})
    assert respuesta.is_error
    assert stock(ruta_db, SKU) == 880


# ------------------------------------------------------------ cuadro obligatorio
@pytest.fixture
def estricto(ruta_db: Path, reloj: RelojFalso) -> ServidorAuditado:
    return crear_servidor(Config(ruta_db=ruta_db, escritura_habilitada=True, exigir_cuadro=True), reloj=reloj)


def test_con_cuadro_obligatorio_no_alcanza_con_el_token(
    estricto: ServidorAuditado, modo: str, ruta_db: Path,
) -> None:
    usuario = Usuario("accept", {"aplicar": True})
    token = proponer(estricto, modo, usuario)
    mensaje = error(llamar(estricto, modo, None, "confirmar_cambio", token=token))
    assert "DISTRIBUIDORA_EXIGIR_CUADRO" in mensaje
    assert "no aprobó" not in mensaje  # la persona no rechazó nada: el cliente no pudo preguntarle
    assert stock(ruta_db, SKU) == 880

    ultima = auditoria(ruta_db)[-1]
    assert (ultima["herramienta"], ultima["ok"]) == ("confirmar_cambio", 0)
    assert token not in ultima["parametros"] + ultima["resultado"]

    # El intento gastó el token: tampoco sirve después desde un cliente con cuadro.
    assert "ya usado" in error(llamar(estricto, modo, usuario, "confirmar_cambio", token=token))
    assert stock(ruta_db, SKU) == 880


@pytest.mark.parametrize("accion, final", [("accept", 900), ("decline", 880)])
def test_con_cuadro_obligatorio_decide_la_persona(
    estricto: ServidorAuditado, modo: str, ruta_db: Path, accion: str, final: int,
) -> None:
    usuario = Usuario(accion, {"aplicar": True} if accion == "accept" else None)
    respuesta = llamar(estricto, modo, usuario, "confirmar_cambio", token=proponer(estricto, modo, usuario))
    assert len(usuario.preguntas) == 1
    if accion == "accept":
        assert datos(respuesta)["aprobacion"] == "cuadro_de_confirmacion"
    else:
        assert "no aprobó" in error(respuesta)
    assert stock(ruta_db, SKU) == final


def test_cuadro_obligatorio_no_habilita_la_escritura(modo: str, ruta_db: Path) -> None:
    solo_lectura = crear_servidor(Config(ruta_db=ruta_db, exigir_cuadro=True))
    assert "solo lectura" in error(llamar(solo_lectura, modo, None, "confirmar_cambio", token="x" * 32))


def test_las_instrucciones_avisan_que_el_cuadro_es_obligatorio(
    servidor: ServidorAuditado, estricto: ServidorAuditado,
) -> None:
    assert "obligatorio" in estricto.instructions
    assert "obligatorio" not in servidor.instructions


# ---------------------------------------------------------------------- remitos
RENGLONES = [{"sku": "ALM-012", "cantidad": 200}, {"sku": SKU, "cantidad": 20}]


def proponer_remito(servidor: ServidorAuditado, modo: str, usuario: Usuario) -> str:
    return datos(llamar(servidor, modo, usuario, "proponer_remito", numero="4512", renglones=RENGLONES))["token"]


def test_un_solo_cuadro_aprueba_el_remito_entero(servidor: ServidorAuditado, modo: str, ruta_db: Path) -> None:
    usuario = Usuario("accept", {"aplicar": True})
    token = proponer_remito(servidor, modo, usuario)
    resultado = datos(llamar(servidor, modo, usuario, "confirmar_cambio", token=token))

    assert resultado["aprobacion"] == "cuadro_de_confirmacion"
    [pregunta] = usuario.preguntas
    assert "Remito 4512" in pregunta
    assert "0 → 200" in pregunta and "880 → 900" in pregunta
    assert (stock(ruta_db, "ALM-012"), stock(ruta_db, SKU)) == (200, 900)


def test_rechazar_el_remito_no_aplica_ningun_renglon(servidor: ServidorAuditado, modo: str, ruta_db: Path) -> None:
    usuario = Usuario("decline")
    token = proponer_remito(servidor, modo, usuario)
    assert "no aprobó" in error(llamar(servidor, modo, usuario, "confirmar_cambio", token=token))
    assert (stock(ruta_db, "ALM-012"), stock(ruta_db, SKU)) == (0, 880)
    assert "ya usado" in error(llamar(servidor, modo, usuario, "confirmar_cambio", token=token))


# --------------------------------------------------------------------- deshacer
@pytest.mark.parametrize("accion, final", [("accept", 880), ("decline", 900)])
def test_el_cuadro_muestra_que_se_va_a_deshacer(
    servidor: ServidorAuditado, modo: str, ruta_db: Path, accion: str, final: int,
) -> None:
    aprobar = Usuario("accept", {"aplicar": True})
    aplicado = datos(llamar(servidor, modo, aprobar, "confirmar_cambio", token=proponer(servidor, modo, aprobar)))

    usuario = Usuario(accion, {"aplicar": True} if accion == "accept" else None)
    propuesta = datos(llamar(servidor, modo, usuario, "proponer_deshacer", movimiento_id=aplicado["movimiento_id"]))
    assert usuario.preguntas == []
    llamar(servidor, modo, usuario, "confirmar_cambio", token=propuesta["token"])
    [pregunta] = usuario.preguntas
    for esperado in ("DESHACER", "Ingreso remito 4512", f"Movimiento {aplicado['movimiento_id']}", "900 → 880"):
        assert esperado in pregunta
    assert stock(ruta_db, SKU) == final
