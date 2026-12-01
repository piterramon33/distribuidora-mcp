"""Registro de auditoría: una fila por cada llamada a herramienta.

Se registran las llamadas exitosas y las fallidas (validación, modo solo
lectura, token vencido, herramienta inexistente, errores inesperados).
El token de confirmación nunca se guarda, ni en los parámetros ni en el
resultado: se reemplaza por una marca.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from distribuidora_mcp.db import conexion_escritura

logger = logging.getLogger(__name__)

CAMPOS_SENSIBLES = frozenset({"token"})
MARCA_OCULTO = "[oculto]"
MAX_LARGO_RESULTADO = 4000

Reloj = Callable[[], datetime]


def ahora_utc() -> datetime:
    return datetime.now(timezone.utc)


def ocultar_sensibles(parametros: Mapping[str, Any]) -> dict[str, Any]:
    return {k: (MARCA_OCULTO if k in CAMPOS_SENSIBLES else v) for k, v in parametros.items()}


def ocultar_en_resultado(texto: str) -> str:
    """Si el resultado es un objeto JSON, oculta sus campos sensibles
    (proponer_ajuste_stock devuelve el token en su respuesta)."""
    try:
        datos = json.loads(texto)
    except (ValueError, TypeError):
        return texto
    if not isinstance(datos, dict) or not CAMPOS_SENSIBLES & datos.keys():
        return texto
    return _a_json(ocultar_sensibles(datos))


def _a_json(valor: Any) -> str:
    return json.dumps(valor, ensure_ascii=False, default=str, sort_keys=True)


def _recortar(texto: str) -> str:
    if len(texto) <= MAX_LARGO_RESULTADO:
        return texto
    return texto[:MAX_LARGO_RESULTADO] + f"... [recortado, {len(texto)} caracteres]"


class Auditoria:
    def __init__(self, ruta_db: Path, reloj: Reloj = ahora_utc) -> None:
        self._ruta_db = ruta_db
        self._reloj = reloj

    def registrar(self, herramienta: str, parametros: Mapping[str, Any] | None,
                  resultado: str, ok: bool) -> None:
        """Guarda la llamada. Si la escritura falla, lo deja en el log (stderr)
        y no interrumpe la respuesta al cliente."""
        fila = (
            self._reloj().isoformat(timespec="seconds"),
            herramienta,
            _recortar(_a_json(ocultar_sensibles(parametros or {}))),
            _recortar(ocultar_en_resultado(resultado)),
            1 if ok else 0,
        )
        try:
            with conexion_escritura(self._ruta_db) as conexion:
                conexion.execute(
                    "INSERT INTO auditoria (fecha, herramienta, parametros, resultado, ok) "
                    "VALUES (?, ?, ?, ?, ?)", fila)
        except Exception:
            logger.exception("No se pudo registrar la auditoría de %s", herramienta)
