"""Genera docs/demo-remito.gif, la demo del README.

Corre el servidor de verdad contra una base temporal con los datos de ejemplo y
dibuja lo que se intercambia: la llamada, la respuesta, la pregunta del cuadro
de confirmación y el resultado. No es una captura de Claude: las llamadas y la
aprobación las hace este script, y la imagen lo aclara.

Uso (Pillow no es dependencia del proyecto):
    uv run --with pillow python scripts/generar_demo.py
    uv run --with pillow python scripts/generar_demo.py --fuente ruta/a/monoespaciada.ttf
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

import anyio
from mcp import Client
from mcp.types import ElicitResult

# Permite correr el script sin instalar el paquete.
RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))

from distribuidora_mcp.config import Config  # noqa: E402
from distribuidora_mcp.datos_ejemplo import crear_base  # noqa: E402
from distribuidora_mcp.server import crear_servidor  # noqa: E402

PEDIDO = ["Llegó el remito 4513: 200 paquetes de polenta,",
          "50 de café molido y 100 de crema de leche. Cargalo."]
NUMERO = "4513"
RENGLONES = [
    {"sku": "ALM-012", "cantidad": 200},
    {"sku": "ALM-015", "cantidad": 50},
    {"sku": "LAC-007", "cantidad": 100},
]

ANCHO, ALTO, MARGEN = 900, 560, 32
TAMANO, INTERLINEA = 18, 27
FONDO, BARRA, BORDE = "#0f172a", "#1e293b", "#475569"
TEXTO, TENUE, TITULO = "#e2e8f0", "#94a3b8", "#7dd3fc"
AVISO, BIEN = "#fcd34d", "#86efac"
PIE = "Corrida real del servidor con un cliente de prueba. No es la interfaz de Claude."

Linea = tuple[str, str]


async def _conversar(ruta_db: Path) -> dict[str, Any]:
    """Propone y confirma el remito. Devuelve solo lo que respondió el servidor."""
    preguntas: list[Any] = []

    async def aprobar(_contexto: Any, parametros: Any) -> ElicitResult:
        preguntas.append(parametros)
        return ElicitResult(action="accept", content={"aplicar": True})

    async def llamar(cliente: Client, herramienta: str, **argumentos: Any) -> dict[str, Any]:
        respuesta = await cliente.call_tool(herramienta, argumentos)
        texto = respuesta.content[0].text
        if respuesta.is_error:
            raise RuntimeError(f"{herramienta}: {texto}")
        return json.loads(texto)

    servidor = crear_servidor(Config(ruta_db=ruta_db, escritura_habilitada=True))
    async with Client(servidor, elicitation_callback=aprobar) as cliente:
        propuesta = await llamar(cliente, "proponer_remito", numero=NUMERO, renglones=RENGLONES)
        resultado = await llamar(cliente, "confirmar_cambio", token=propuesta["token"])

    [pregunta] = preguntas
    casilla = pregunta.requested_schema["properties"]["aplicar"]["title"]
    return {"propuesta": propuesta, "pregunta": pregunta.message, "casilla": casilla,
            "resultado": resultado}


def _pantallas(corrida: dict[str, Any]) -> list[tuple[str, list[list[Linea]]]]:
    """Título de cada pantalla y los bloques que van apareciendo en ella."""
    propuesta, resultado = corrida["propuesta"], corrida["resultado"]
    booleano = {True: "true", False: "false"}
    return [
        ("1 de 3 · Proponer", [
            [("Pedido de ejemplo", TENUE), *[(f"  {linea}", TEXTO) for linea in PEDIDO]],
            [("Llamada", TENUE), (f'  proponer_remito(numero="{NUMERO}", renglones=[', TITULO),
             *[(f'    {{sku: "{r["sku"]}", cantidad: {r["cantidad"]}}},', TITULO) for r in RENGLONES],
             ("  ])", TITULO)],
            [("Respuesta del servidor", TENUE),
             (f'  aplicado: {booleano[propuesta["aplicado"]]}'
              f'   el token vence en {propuesta["vence_en_segundos"]} s', AVISO)],
        ]),
        ("2 de 3 · Confirmar", [
            [("Llamada", TENUE), ("  confirmar_cambio(token)", TITULO)],
            [("El servidor le pregunta a la persona", TENUE),
             *[(f"  {linea}", TEXTO) for linea in corrida["pregunta"].splitlines()],
             ("", TEXTO), (f'  Casilla: "{corrida["casilla"]}"', TEXTO)],
            [("Respuesta (en esta demo la manda el script)", TENUE),
             ("  aceptar, con la casilla marcada", BIEN)],
        ]),
        ("3 de 3 · Resultado", [
            [("Respuesta del servidor", TENUE),
             (f'  aplicado: {booleano[resultado["aplicado"]]}', BIEN),
             (f'  aprobacion: {resultado["aprobacion"]}', BIEN)],
            [("Stock", TENUE),
             *[(f'  {r["sku"]}   {r["stock_anterior"]:>3} → {r["stock_nuevo"]:>3}   ({r["cantidad"]:+d})', TEXTO)
               for r in resultado["renglones"]]],
            [("Los tres renglones se aplican juntos o no se aplica ninguno.", TENUE),
             ("La llamada queda registrada en la tabla de auditoría.", TENUE)],
        ]),
    ]


def _dibujar(pantallas: list[tuple[str, list[list[Linea]]]], fuente: Path, destino: Path) -> None:
    from PIL import Image, ImageDraw, ImageFont

    normal = ImageFont.truetype(str(fuente), TAMANO)
    chica = ImageFont.truetype(str(fuente), TAMANO - 3)
    cuadros, duraciones = [], []
    for titulo, bloques in pantallas:
        for visibles in range(1, len(bloques) + 1):
            imagen = Image.new("RGB", (ANCHO, ALTO), FONDO)
            lapiz = ImageDraw.Draw(imagen)
            lapiz.rectangle((0, 0, ANCHO, 48), fill=BARRA)
            lapiz.text((MARGEN, 14), titulo, font=normal, fill=TITULO)
            nombre = "distribuidora-mcp"
            lapiz.text((ANCHO - MARGEN - lapiz.textlength(nombre, font=normal), 14), nombre, font=normal, fill=TENUE)
            y = 70
            for bloque in bloques[:visibles]:
                for texto, color in bloque:
                    if MARGEN + lapiz.textlength(texto, font=normal) > ANCHO - MARGEN:
                        raise ValueError(f"La línea no entra en la imagen: {texto}")
                    lapiz.text((MARGEN, y), texto, font=normal, fill=color)
                    y += INTERLINEA
                y += INTERLINEA // 2
            if y > ALTO - 44:
                raise ValueError(f"La pantalla {titulo!r} no entra en la imagen")
            lapiz.line((MARGEN, ALTO - 44, ANCHO - MARGEN, ALTO - 44), fill=BORDE)
            lapiz.text((MARGEN, ALTO - 32), PIE, font=chica, fill=TENUE)
            cuadros.append(imagen.quantize(colors=64, dither=Image.Dither.NONE))
            duraciones.append(1800)
        duraciones[-1] = 5000  # tiempo para leer la pantalla completa
    destino.parent.mkdir(parents=True, exist_ok=True)
    cuadros[0].save(destino, save_all=True, append_images=cuadros[1:], duration=duraciones, loop=0, optimize=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fuente", type=Path, default=Path("C:/Windows/Fonts/consola.ttf"),
                        help="Fuente monoespaciada .ttf (por defecto Consolas)")
    parser.add_argument("--salida", type=Path, default=RAIZ / "docs" / "demo-remito.gif")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory() as carpeta:
        ruta_db = Path(carpeta) / "demo.db"
        crear_base(ruta_db, hasta=date(2026, 6, 30), semilla=42)
        corrida = anyio.run(_conversar, ruta_db)
    _dibujar(_pantallas(corrida), args.fuente, args.salida)
    print(f"Demo guardada en {args.salida} ({args.salida.stat().st_size / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
