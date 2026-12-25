"""Tests de punta a punta: cada herramienta se llama a través del servidor MCP,
igual que lo haría Claude, así se prueban también la validación de argumentos
del SDK, la traducción de errores y la auditoría."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import Client, StdioServerParameters
from mcp.types import CallToolResult

from distribuidora_mcp.config import Config
from distribuidora_mcp.server import ServidorAuditado, crear_servidor
from tests.test_cambios import RelojFalso

RAIZ = Path(__file__).resolve().parents[1]
HERRAMIENTAS = {
    "buscar_producto", "stock_producto", "pedidos_por_estado",
    "ventas_por_periodo", "productos_a_reponer", "proponer_ajuste_stock",
    "proponer_remito", "proponer_deshacer", "confirmar_cambio",
}


def llamar(servidor: ServidorAuditado, herramienta: str, **argumentos: Any) -> CallToolResult:
    async def _llamar() -> CallToolResult:
        async with Client(servidor) as cliente:
            return await cliente.call_tool(herramienta, argumentos)
    return anyio.run(_llamar)


def datos(resultado: CallToolResult) -> dict[str, Any]:
    assert not resultado.is_error, resultado.content
    return json.loads(resultado.content[0].text)


def error(resultado: CallToolResult) -> str:
    assert resultado.is_error
    return resultado.content[0].text


def auditoria(ruta: Path) -> list[sqlite3.Row]:
    with sqlite3.connect(ruta) as conexion:
        conexion.row_factory = sqlite3.Row
        return conexion.execute("SELECT * FROM auditoria ORDER BY id").fetchall()


def stock(ruta: Path, sku: str) -> int:
    with sqlite3.connect(ruta) as conexion:
        return conexion.execute("SELECT stock FROM productos WHERE sku = ?", (sku,)).fetchone()[0]


@pytest.fixture
def reloj() -> RelojFalso:
    return RelojFalso()


@pytest.fixture
def solo_lectura(ruta_db: Path) -> ServidorAuditado:
    return crear_servidor(Config(ruta_db=ruta_db))


@pytest.fixture
def con_escritura(ruta_db: Path, reloj: RelojFalso) -> ServidorAuditado:
    return crear_servidor(Config(ruta_db=ruta_db, escritura_habilitada=True), reloj=reloj)


# ---------------------------------------------------------------- descubrimiento
def test_expone_las_nueve_herramientas_con_sus_anotaciones(solo_lectura: ServidorAuditado) -> None:
    async def _listar():
        async with Client(solo_lectura) as cliente:
            return (await cliente.list_tools()).tools
    herramientas = {h.name: h for h in anyio.run(_listar)}

    assert set(herramientas) == HERRAMIENTAS
    for nombre in ("buscar_producto", "stock_producto", "productos_a_reponer", "pedidos_por_estado",
                   "ventas_por_periodo"):
        assert herramientas[nombre].annotations.read_only_hint is True
    for nombre in ("proponer_ajuste_stock", "proponer_remito", "proponer_deshacer"):
        assert herramientas[nombre].annotations.read_only_hint is False
        assert herramientas[nombre].annotations.destructive_hint is False
        assert "aprobación explícita" in herramientas[nombre].description
    assert herramientas["confirmar_cambio"].annotations.destructive_hint is True
    # El modelo ve qué lleva cada renglón del remito, no una lista sin forma.
    esquema = json.dumps(herramientas["proponer_remito"].input_schema)
    assert '"cantidad"' in esquema and '"sku"' in esquema


# ------------------------------------------------------- herramientas de lectura
def test_buscar_producto(solo_lectura: ServidorAuditado) -> None:
    resultado = datos(llamar(solo_lectura, "buscar_producto", texto="yerba"))
    assert [p["sku"] for p in resultado["productos"]] == ["ALM-010"]


def test_stock_producto(solo_lectura: ServidorAuditado) -> None:
    assert datos(llamar(solo_lectura, "stock_producto", sku="LAC-001"))["stock"] == 1150
    assert "No existe el SKU" in error(llamar(solo_lectura, "stock_producto", sku="ZZZ-000"))


def test_productos_a_reponer(solo_lectura: ServidorAuditado) -> None:
    resultado = datos(llamar(solo_lectura, "productos_a_reponer"))
    assert resultado["productos"][0]["sku"] == "LAC-007"
    assert "entre 1 y 100" in error(llamar(solo_lectura, "productos_a_reponer", limite=-1))


def test_pedidos_por_estado(solo_lectura: ServidorAuditado) -> None:
    resultado = datos(llamar(solo_lectura, "pedidos_por_estado", estado="enviado", limite=3))
    assert resultado["mostrados"] <= 3
    assert "Estados permitidos" in error(llamar(solo_lectura, "pedidos_por_estado", estado="robado"))
    assert "entre 1 y 100" in error(llamar(solo_lectura, "pedidos_por_estado", estado="enviado", limite=-1))


def test_ventas_por_periodo(solo_lectura: ServidorAuditado) -> None:
    resultado = datos(llamar(solo_lectura, "ventas_por_periodo", desde="2026-05-01", hasta="2026-05-31"))
    assert resultado["totales"]["pedidos"] > 0
    assert "posterior" in error(llamar(solo_lectura, "ventas_por_periodo", desde="2026-05-31", hasta="2026-05-01"))


# --------------------------------------------------------- escritura en 2 pasos
def test_proponer_y_confirmar(con_escritura: ServidorAuditado, ruta_db: Path) -> None:
    propuesta = datos(llamar(con_escritura, "proponer_ajuste_stock",
                             sku="CON-001", cantidad=-80, motivo="Latas abolladas, baja de stock"))
    assert stock(ruta_db, "CON-001") == 880  # proponer no cambia nada

    confirmado = datos(llamar(con_escritura, "confirmar_cambio", token=propuesta["token"]))
    assert confirmado["stock_nuevo"] == 800
    assert stock(ruta_db, "CON-001") == 800
    assert "ya usado" in error(llamar(con_escritura, "confirmar_cambio", token=propuesta["token"]))


def test_token_vencido(con_escritura: ServidorAuditado, reloj: RelojFalso, ruta_db: Path) -> None:
    token = datos(llamar(con_escritura, "proponer_ajuste_stock",
                         sku="CON-001", cantidad=20, motivo="Ingreso de mercadería"))["token"]
    reloj.avanzar(5 * 60 + 1)
    assert "venció" in error(llamar(con_escritura, "confirmar_cambio", token=token))
    assert stock(ruta_db, "CON-001") == 880


def test_escritura_en_modo_solo_lectura(solo_lectura: ServidorAuditado, ruta_db: Path) -> None:
    mensaje = error(llamar(solo_lectura, "proponer_ajuste_stock",
                           sku="CON-001", cantidad=20, motivo="Ingreso de mercadería"))
    assert "modo solo lectura" in mensaje
    assert "DISTRIBUIDORA_PERMITIR_ESCRITURA=si" in mensaje
    assert "modo solo lectura" in error(llamar(solo_lectura, "confirmar_cambio", token="x" * 32))
    assert stock(ruta_db, "CON-001") == 880


def test_proponer_y_confirmar_remito(con_escritura: ServidorAuditado, ruta_db: Path) -> None:
    renglones = [{"sku": "ALM-012", "cantidad": 200}, {"sku": "CON-001", "cantidad": 20}]
    propuesta = datos(llamar(con_escritura, "proponer_remito", numero="4512", renglones=renglones))
    assert (stock(ruta_db, "ALM-012"), stock(ruta_db, "CON-001")) == (0, 880)

    assert datos(llamar(con_escritura, "confirmar_cambio", token=propuesta["token"]))["remito"] == "4512"
    assert (stock(ruta_db, "ALM-012"), stock(ruta_db, "CON-001")) == (200, 900)

    filas = auditoria(ruta_db)
    assert json.loads(filas[0]["parametros"]) == {"numero": "4512", "renglones": renglones}
    assert not any(propuesta["token"] in (f["parametros"] + f["resultado"]) for f in filas)


def test_remito_con_los_renglones_como_texto_json(con_escritura: ServidorAuditado) -> None:
    """Algunos clientes mandan las listas anidadas como una cadena JSON."""
    renglones = json.dumps([{"sku": "ALM-012", "cantidad": 200}])
    resultado = datos(llamar(con_escritura, "proponer_remito", numero="4512", renglones=renglones))
    assert [r["sku"] for r in resultado["renglones"]] == ["ALM-012"]


@pytest.mark.parametrize("renglon", [
    {"sku": "ALM-012"},
    {"sku": "ALM-012", "cantidad": True},
    {"sku": "ALM-012", "cantidad": "muchas"},
    {"sku": "ALM-012", "cantidad": 5, "precio": 100},  # un campo desconocido no se ignora en silencio
])
def test_remito_con_un_renglon_mal_formado(con_escritura: ServidorAuditado, renglon: dict[str, Any]) -> None:
    assert llamar(con_escritura, "proponer_remito", numero="4512", renglones=[renglon]).is_error


def test_un_remito_del_tamano_maximo_entra_entero_en_la_auditoria(
    con_escritura: ServidorAuditado, ruta_db: Path,
) -> None:
    with sqlite3.connect(ruta_db) as conexion:
        skus = [f[0] for f in conexion.execute("SELECT sku FROM productos ORDER BY sku LIMIT 20")]
    token = datos(llamar(con_escritura, "proponer_remito", numero="0001-00004512",
                         renglones=[{"sku": s, "cantidad": 100_000} for s in skus]))["token"]
    llamar(con_escritura, "confirmar_cambio", token=token)
    guardado = json.loads(auditoria(ruta_db)[-1]["resultado"])  # si estuviera recortado no sería JSON
    assert guardado["aprobacion"] == "solo_token"
    assert [r["sku"] for r in guardado["renglones"]] == skus


def test_deshacer_con_el_numero_que_da_stock_producto(con_escritura: ServidorAuditado, ruta_db: Path) -> None:
    ajuste = datos(llamar(con_escritura, "proponer_ajuste_stock", sku="CON-001", cantidad=20, motivo="Cargado por error"))
    aplicado = datos(llamar(con_escritura, "confirmar_cambio", token=ajuste["token"]))
    ultimo = datos(llamar(con_escritura, "stock_producto", sku="CON-001"))["ultimo_ajuste"]
    assert ultimo["movimiento_id"] == aplicado["movimiento_id"]

    propuesta = datos(llamar(con_escritura, "proponer_deshacer", movimiento_id=ultimo["movimiento_id"]))
    assert stock(ruta_db, "CON-001") == 900  # proponer no cambia nada
    assert datos(llamar(con_escritura, "confirmar_cambio", token=propuesta["token"]))["deshecho"] is True
    assert stock(ruta_db, "CON-001") == 880
    assert "ya se deshizo" in error(llamar(con_escritura, "proponer_deshacer", movimiento_id=ultimo["movimiento_id"]))
    assert not any(propuesta["token"] in (f["parametros"] + f["resultado"]) for f in auditoria(ruta_db))


def test_deshacer_un_remito_del_tamano_maximo_entra_en_la_auditoria(
    con_escritura: ServidorAuditado, ruta_db: Path,
) -> None:
    with sqlite3.connect(ruta_db) as conexion:
        skus = [f[0] for f in conexion.execute("SELECT sku FROM productos ORDER BY sku LIMIT 20")]
    token = datos(llamar(con_escritura, "proponer_remito", numero="0001-00004512",
                         renglones=[{"sku": s, "cantidad": 100_000} for s in skus]))["token"]
    remito = datos(llamar(con_escritura, "confirmar_cambio", token=token))
    propuesta = datos(llamar(con_escritura, "proponer_deshacer", movimiento_id=remito["renglones"][0]["movimiento_id"]))
    llamar(con_escritura, "confirmar_cambio", token=propuesta["token"])
    guardado = json.loads(auditoria(ruta_db)[-1]["resultado"])  # si estuviera recortado no sería JSON
    assert [r["sku"] for r in guardado["renglones"]] == skus


def test_cantidad_de_tipo_incorrecto(con_escritura: ServidorAuditado) -> None:
    resultado = llamar(con_escritura, "proponer_ajuste_stock", sku="CON-001", cantidad="muchas", motivo="Ingreso")
    assert resultado.is_error


# -------------------------------------------------------------------- auditoría
def test_cada_llamada_deja_una_fila_de_auditoria(con_escritura: ServidorAuditado, ruta_db: Path) -> None:
    llamar(con_escritura, "buscar_producto", texto="arroz")
    llamar(con_escritura, "stock_producto", sku="ZZZ-000")  # falla: no existe
    llamar(con_escritura, "pedidos_por_estado", estado="pendiente", limite="diez")  # falla en el SDK
    llamar(con_escritura, "ventas_por_periodo", desde="2026-05-01", hasta="2026-05-31")
    token = datos(llamar(con_escritura, "proponer_ajuste_stock",
                         sku="ALM-005", cantidad=12, motivo="Ingreso de mercadería"))["token"]
    llamar(con_escritura, "confirmar_cambio", token=token)
    llamar(con_escritura, "herramienta_que_no_existe")

    filas = auditoria(ruta_db)
    assert [(f["herramienta"], f["ok"]) for f in filas] == [
        ("buscar_producto", 1),
        ("stock_producto", 0),
        ("pedidos_por_estado", 0),
        ("ventas_por_periodo", 1),
        ("proponer_ajuste_stock", 1),
        ("confirmar_cambio", 1),
        ("herramienta_que_no_existe", 0),
    ]
    assert json.loads(filas[0]["parametros"]) == {"texto": "arroz"}
    assert "No existe el SKU" in filas[1]["resultado"]
    assert all(f["fecha"].startswith("2026-06-30T10:00") for f in filas)
    # El token no aparece en ninguna parte de la auditoría.
    assert not any(token in (f["parametros"] + f["resultado"]) for f in filas)


def test_los_rechazos_por_solo_lectura_tambien_se_auditan(solo_lectura: ServidorAuditado, ruta_db: Path) -> None:
    llamar(solo_lectura, "proponer_ajuste_stock", sku="CON-001", cantidad=20, motivo="Ingreso de mercadería")
    [fila] = auditoria(ruta_db)
    assert (fila["herramienta"], fila["ok"]) == ("proponer_ajuste_stock", 0)
    assert "solo lectura" in fila["resultado"]


# ------------------------------------------------------------ proceso real stdio
def test_arranca_por_stdio_como_lo_lanza_claude(ruta_db: Path) -> None:
    """Lanza `python -m distribuidora_mcp` como subproceso. Si algo escribiera en
    stdout fuera del protocolo, el cliente no podría inicializar la sesión."""
    parametros = StdioServerParameters(
        command=sys.executable,
        args=["-m", "distribuidora_mcp"],
        env={
            "DISTRIBUIDORA_DB": str(ruta_db),
            "PYTHONPATH": str(RAIZ / "src") + os.pathsep + os.environ.get("PYTHONPATH", ""),
        },
        cwd=str(ruta_db.parent),  # cualquier carpeta: el servidor no depende del cwd
    )

    async def _usar():
        async with Client(parametros, read_timeout_seconds=60) as cliente:
            nombres = {h.name for h in (await cliente.list_tools()).tools}
            resultado = await cliente.call_tool("stock_producto", {"sku": "ALM-001"})
            return nombres, resultado

    nombres, resultado = anyio.run(_usar)
    assert nombres == HERRAMIENTAS
    assert datos(resultado)["stock"] == 420


def test_sin_base_el_proceso_termina_con_un_error_claro(tmp_path: Path) -> None:
    import subprocess

    proceso = subprocess.run(
        [sys.executable, "-m", "distribuidora_mcp"],
        env={**os.environ, "DISTRIBUIDORA_DB": str(tmp_path / "falta.db"), "PYTHONPATH": str(RAIZ / "src")},
        capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
    )
    assert proceso.returncode == 1
    assert proceso.stdout == ""
    assert "crear_base_ejemplo" in proceso.stderr
