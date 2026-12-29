"""Configuración del servidor, leída de variables de entorno.

El servidor arranca en modo solo lectura salvo que se defina
DISTRIBUIDORA_PERMITIR_ESCRITURA con el valor exacto "si". Con
DISTRIBUIDORA_EXIGIR_CUADRO, además, solo aplica los cambios que la persona
aprueba en el cuadro de confirmación.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

VAR_RUTA_DB = "DISTRIBUIDORA_DB"
VAR_ESCRITURA = "DISTRIBUIDORA_PERMITIR_ESCRITURA"
VALOR_ESCRITURA_HABILITADA = "si"
VAR_EXIGIR_CUADRO = "DISTRIBUIDORA_EXIGIR_CUADRO"
VALORES_CUADRO_OPCIONAL = ("", "no")

# Vigencia del token que devuelve proponer_ajuste_stock.
TTL_TOKEN_SEGUNDOS = 5 * 60

# Raíz del repositorio: src/distribuidora_mcp/config.py -> sube dos niveles.
RAIZ_REPO = Path(__file__).resolve().parents[2]
RUTA_DB_POR_DEFECTO = RAIZ_REPO / "datos" / "distribuidora.db"


@dataclass(frozen=True)
class Config:
    ruta_db: Path
    escritura_habilitada: bool = False
    exigir_cuadro: bool = False
    ttl_token_segundos: int = TTL_TOKEN_SEGUNDOS


def cargar_config(entorno: Mapping[str, str] | None = None) -> Config:
    """Arma la configuración a partir del entorno (os.environ por defecto).

    La ruta de la base siempre se resuelve a absoluta, porque Claude Desktop
    lanza el servidor desde una carpeta de trabajo que no controlamos.
    """
    entorno = os.environ if entorno is None else entorno

    ruta_texto = entorno.get(VAR_RUTA_DB, "").strip()
    ruta = Path(ruta_texto).expanduser() if ruta_texto else RUTA_DB_POR_DEFECTO
    if not ruta.is_absolute():
        ruta = (RAIZ_REPO / ruta).resolve()

    # Solo el valor exacto habilita la escritura: "SI", "true", "1" o vacío no.
    escritura = entorno.get(VAR_ESCRITURA, "") == VALOR_ESCRITURA_HABILITADA

    # Al revés que la escritura: esta opción protege, así que un valor que no se
    # entiende ("true", "1", un error de tipeo) la deja activada, no apagada.
    exigir_cuadro = entorno.get(VAR_EXIGIR_CUADRO, "").strip().lower() not in VALORES_CUADRO_OPCIONAL

    return Config(ruta_db=ruta, escritura_habilitada=escritura, exigir_cuadro=exigir_cuadro)
