"""Ajustes de stock con doble confirmación.

1. `proponer_ajuste_stock` valida, calcula el resultado y devuelve un token.
   No toca ninguna tabla del negocio: la propuesta vive en memoria y el token
   se guarda solo como hash.
2. `confirmar_cambio` consume el token (una sola vez) y aplica el cambio en una
   transacción que también registra el movimiento.

Límite de diseño: el token garantiza que lo que se confirma es exactamente lo que
se propuso y que vence a los 5 minutos, pero no prueba que un humano aprobó. Si el
cliente soporta elicitation, el servidor le pide la aprobación directamente al
usuario con un cuadro de confirmación (ver `server.py`). Si no la soporta, la
aprobación la dan el cliente MCP (Claude pide permiso antes de ejecutar cada
herramienta) y la descripción de la herramienta, que le indica al modelo que
pregunte.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from distribuidora_mcp import validacion as v
from distribuidora_mcp.auditoria import Reloj, ahora_utc
from distribuidora_mcp.config import TTL_TOKEN_SEGUNDOS, VALOR_ESCRITURA_HABILITADA, VAR_ESCRITURA
from distribuidora_mcp.db import conexion_escritura, conexion_lectura
from distribuidora_mcp.errores import ConflictoDeStock, ErrorToken, EscrituraDeshabilitada, NoEncontrado

MENSAJE_SOLO_LECTURA = (
    "El servidor está en modo solo lectura: no se pueden proponer ni confirmar cambios. "
    f"Para habilitar la escritura, definí {VAR_ESCRITURA}={VALOR_ESCRITURA_HABILITADA} "
    "en la configuración del cliente MCP y reiniciá el servidor."
)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Propuesta:
    sku: str
    nombre: str
    unidad: str
    cantidad: int
    motivo: str
    stock_anterior: int
    stock_resultante: int
    vence: datetime

    def resumen(self) -> str:
        signo = "+" if self.cantidad > 0 else ""
        return (f"Ajuste de stock de {self.sku} ({self.nombre}): {self.stock_anterior} → "
                f"{self.stock_resultante} {self.unidad}(s) ({signo}{self.cantidad}). Motivo: {self.motivo}")


class Cambios:
    def __init__(self, ruta_db: Path, *, escritura_habilitada: bool,
                 ttl_segundos: int = TTL_TOKEN_SEGUNDOS, reloj: Reloj = ahora_utc) -> None:
        self._ruta_db = ruta_db
        self._escritura_habilitada = escritura_habilitada
        self._ttl = timedelta(seconds=ttl_segundos)
        self._reloj = reloj
        self._pendientes: dict[str, Propuesta] = {}
        self._candado = threading.Lock()

    @property
    def escritura_habilitada(self) -> bool:
        return self._escritura_habilitada

    def pendientes(self) -> int:
        with self._candado:
            return len(self._pendientes)

    def _exigir_escritura(self) -> None:
        if not self._escritura_habilitada:
            raise EscrituraDeshabilitada(MENSAJE_SOLO_LECTURA)

    def _descartar_vencidas(self, ahora: datetime) -> None:
        for clave in [k for k, p in self._pendientes.items() if ahora >= p.vence]:
            del self._pendientes[clave]

    # ---------------------------------------------------------------- proponer
    def proponer_ajuste_stock(self, sku: Any, cantidad: Any, motivo: Any) -> dict[str, Any]:
        self._exigir_escritura()
        sku = v.sku(sku)
        cantidad = v.cantidad_ajuste(cantidad)
        motivo = v.motivo(motivo)

        with conexion_lectura(self._ruta_db) as conexion:
            producto = conexion.execute(
                "SELECT nombre, unidad, stock FROM productos WHERE sku = ? LIMIT 1", (sku,)).fetchone()
        if producto is None:
            raise NoEncontrado(f"No existe el SKU {sku}. Probá con buscar_producto.")

        resultante = producto["stock"] + cantidad
        if resultante < 0:
            raise ConflictoDeStock(
                f"El ajuste dejaría el stock de {sku} en {resultante}: hay {producto['stock']} "
                f"y querés restar {abs(cantidad)}. El stock no puede ser negativo.")

        ahora = self._reloj()
        propuesta = Propuesta(
            sku=sku, nombre=producto["nombre"], unidad=producto["unidad"], cantidad=cantidad,
            motivo=motivo, stock_anterior=producto["stock"], stock_resultante=resultante,
            vence=ahora + self._ttl,
        )
        token = secrets.token_urlsafe(24)
        with self._candado:
            self._descartar_vencidas(ahora)
            self._pendientes[hash_token(token)] = propuesta

        return {
            "token": token,
            "vence": propuesta.vence.isoformat(timespec="seconds"),
            "vence_en_segundos": int(self._ttl.total_seconds()),
            "resumen": propuesta.resumen(),
            "sku": sku,
            "cantidad": cantidad,
            "stock_actual": propuesta.stock_anterior,
            "stock_resultante": resultante,
            "motivo": motivo,
            "aplicado": False,
            "siguiente_paso": (
                "Mostrale el resumen al usuario y llamá a confirmar_cambio con este token solo si "
                "lo aprueba explícitamente. Si no lo aprueba, no hagas nada: el token vence solo."),
        }

    # ------------------------------------------------- consultar y descartar
    def ver_propuesta(self, token: Any) -> Propuesta:
        """Devuelve la propuesta de un token SIN consumirlo.

        La usa el cuadro de confirmación (elicitation) para mostrarle al usuario
        qué va a aprobar. Un token vencido se descarta acá mismo.
        """
        self._exigir_escritura()
        clave = hash_token(v.token(token))
        with self._candado:
            propuesta = self._pendientes.get(clave)
            if propuesta is not None and self._reloj() >= propuesta.vence:
                del self._pendientes[clave]
                raise ErrorToken("El token venció (dura 5 minutos). No se aplicó nada; proponé el ajuste de nuevo.")
        if propuesta is None:
            raise ErrorToken("Token inexistente o ya usado. Proponé el ajuste de nuevo con proponer_ajuste_stock.")
        return propuesta

    def descartar(self, token: Any) -> bool:
        """Anula un token pendiente (por ejemplo, si el usuario rechazó el cambio)."""
        clave = hash_token(v.token(token))
        with self._candado:
            return self._pendientes.pop(clave, None) is not None

    # --------------------------------------------------------------- confirmar
    def confirmar_cambio(self, token: Any) -> dict[str, Any]:
        self._exigir_escritura()
        token = v.token(token)
        clave = hash_token(token)

        # El token se consume acá, antes de cualquier otra verificación:
        # vencido, en conflicto o aplicado, no sirve más.
        with self._candado:
            propuesta = self._pendientes.pop(clave, None)
        if propuesta is None:
            raise ErrorToken("Token inexistente o ya usado. Proponé el ajuste de nuevo con proponer_ajuste_stock.")
        if self._reloj() >= propuesta.vence:
            raise ErrorToken("El token venció (dura 5 minutos). No se aplicó nada; proponé el ajuste de nuevo.")

        fecha = self._reloj().isoformat(timespec="seconds")
        with conexion_escritura(self._ruta_db) as conexion:
            fila = conexion.execute(
                "SELECT stock FROM productos WHERE sku = ? LIMIT 1", (propuesta.sku,)).fetchone()
            if fila is None:
                raise NoEncontrado(f"El SKU {propuesta.sku} ya no existe. No se aplicó nada.")
            if fila["stock"] != propuesta.stock_anterior:
                raise ConflictoDeStock(
                    f"El stock de {propuesta.sku} cambió desde la propuesta (era {propuesta.stock_anterior}, "
                    f"ahora es {fila['stock']}). No se aplicó nada; proponé el ajuste de nuevo.")
            actualizado = conexion.execute(
                "UPDATE productos SET stock = ? WHERE sku = ? AND stock = ?",
                (propuesta.stock_resultante, propuesta.sku, propuesta.stock_anterior))
            if actualizado.rowcount != 1:  # pragma: no cover - protegido por BEGIN IMMEDIATE
                raise ConflictoDeStock("No se pudo aplicar el ajuste. No se modificó nada.")
            movimiento = conexion.execute(
                "INSERT INTO movimientos_stock (sku, cantidad, stock_anterior, stock_nuevo, motivo, fecha, token_hash) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (propuesta.sku, propuesta.cantidad, propuesta.stock_anterior, propuesta.stock_resultante,
                 propuesta.motivo, fecha, clave))

        return {
            "aplicado": True,
            "movimiento_id": movimiento.lastrowid,
            "resumen": propuesta.resumen(),
            "sku": propuesta.sku,
            "stock_anterior": propuesta.stock_anterior,
            "stock_nuevo": propuesta.stock_resultante,
            "fecha": fecha,
        }
