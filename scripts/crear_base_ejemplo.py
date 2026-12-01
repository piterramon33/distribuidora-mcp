"""Crea la base SQLite de ejemplo con productos, clientes y pedidos inventados.

Uso:
    python scripts/crear_base_ejemplo.py                 # datos/distribuidora.db
    python scripts/crear_base_ejemplo.py --forzar        # la recrea si ya existe
    python scripts/crear_base_ejemplo.py --ruta C:\\otra\\base.db --hasta 2026-06-30
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

# Permite correr el script sin instalar el paquete.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from distribuidora_mcp.config import cargar_config  # noqa: E402
from distribuidora_mcp.datos_ejemplo import crear_base  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--ruta", type=Path, help="Ruta del archivo .db (por defecto DISTRIBUIDORA_DB o datos/distribuidora.db)")
    parser.add_argument("--hasta", type=date.fromisoformat, help="Fecha del último pedido, AAAA-MM-DD (por defecto hoy)")
    parser.add_argument("--semilla", type=int, default=42, help="Semilla del generador (por defecto 42)")
    parser.add_argument("--forzar", action="store_true", help="Borra y recrea la base si ya existe")
    args = parser.parse_args()

    ruta = (args.ruta or cargar_config().ruta_db).resolve()
    try:
        resumen = crear_base(ruta, hasta=args.hasta, semilla=args.semilla, forzar=args.forzar)
    except FileExistsError as error:
        print(error, file=sys.stderr)
        return 1

    print(f"Base creada en {ruta}")
    print(f"  {resumen.productos} productos, {resumen.clientes} clientes, "
          f"{resumen.pedidos} pedidos ({resumen.items} ítems)")
    print(f"  Pedidos entre {resumen.desde} y {resumen.hasta}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
