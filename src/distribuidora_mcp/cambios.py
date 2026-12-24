"""Ajustes de stock con doble confirmación.

1. `proponer_ajuste_stock` (un producto) o `proponer_remito` (varios) validan,
   calculan el resultado y devuelven un token. No tocan ninguna tabla del negocio:
   la propuesta vive en memoria y el token se guarda solo como hash.
2. `confirmar_cambio` consume el token (una sola vez) y aplica el cambio en una
   transacción que también registra los movimientos. Un remito se aplica entero o
   no se aplica.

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
import sqlite3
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
class Renglon:
    sku: str
    nombre: str
    unidad: str
    cantidad: int
    stock_anterior: int
    stock_resultante: int

    def detalle(self) -> str:
        signo = "+" if self.cantidad > 0 else ""
        return (f"{self.sku} ({self.nombre}): {self.stock_anterior} → "
                f"{self.stock_resultante} {self.unidad}(s) ({signo}{self.cantidad})")


@dataclass(frozen=True)
class Propuesta:
    """Uno o más renglones que se aplican todos juntos o no se aplica ninguno."""

    renglones: tuple[Renglon, ...]
    motivo: str
    vence: datetime
    remito: str | None = None  # None: ajuste de un solo producto
    aviso: str | None = None

    def resumen(self) -> str:
        if self.remito is None:
            return f"Ajuste de stock de {self.renglones[0].detalle()}. Motivo: {self.motivo}"
        lineas = [f"Remito {self.remito}, {len(self.renglones)} producto(s):",
                  *(f"- {r.detalle()}" for r in self.renglones)]
        if self.aviso:
            lineas.append(self.aviso)
        return "\n".join(lineas)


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
            [renglon] = self._armar_renglones(conexion, [(sku, cantidad)])
        if renglon.stock_resultante < 0:
            raise ConflictoDeStock(
                f"El ajuste dejaría el stock de {sku} en {renglon.stock_resultante}: hay {renglon.stock_anterior} "
                f"y querés restar {abs(cantidad)}. El stock no puede ser negativo.")

        return {
            **self._guardar((renglon,), motivo),
            "sku": sku,
            "cantidad": cantidad,
            "stock_actual": renglon.stock_anterior,
            "stock_resultante": renglon.stock_resultante,
        }

    def proponer_remito(self, numero: Any, renglones: Any) -> dict[str, Any]:
        """Ingreso de varios productos con un solo token: se aplica todo o nada."""
        self._exigir_escritura()
        numero = v.numero_remito(numero)
        pedidos = v.renglones_remito(renglones)
        motivo = f"Ingreso remito {numero}"

        with conexion_lectura(self._ruta_db) as conexion:
            armados = self._armar_renglones(conexion, pedidos)
            previo = conexion.execute(
                "SELECT fecha FROM movimientos_stock WHERE motivo = ? ORDER BY id DESC LIMIT 1", (motivo,)).fetchone()
        # Avisa pero no bloquea: dos proveedores pueden usar el mismo número.
        aviso = (f"ATENCIÓN: ya hay un ingreso registrado con el remito {numero} ({previo['fecha'][:10]}). "
                 "Revisá que no sea el mismo.") if previo else None

        return {
            **self._guardar(tuple(armados), motivo, remito=numero, aviso=aviso),
            "remito": numero,
            "aviso": aviso,
            "renglones": [
                {"sku": r.sku, "nombre": r.nombre, "cantidad": r.cantidad,
                 "stock_actual": r.stock_anterior, "stock_resultante": r.stock_resultante}
                for r in armados],
        }

    @staticmethod
    def _armar_renglones(conexion: sqlite3.Connection, pedidos: list[tuple[str, int]]) -> list[Renglon]:
        renglones, faltantes = [], []
        for sku, cantidad in pedidos:
            producto = conexion.execute(
                "SELECT nombre, unidad, stock FROM productos WHERE sku = ? LIMIT 1", (sku,)).fetchone()
            if producto is None:
                faltantes.append(sku)
                continue
            renglones.append(Renglon(
                sku=sku, nombre=producto["nombre"], unidad=producto["unidad"], cantidad=cantidad,
                stock_anterior=producto["stock"], stock_resultante=producto["stock"] + cantidad))
        if faltantes:
            raise NoEncontrado(f"No existe el SKU {', '.join(faltantes)}. Probá con buscar_producto.")
        return renglones

    def _guardar(self, renglones: tuple[Renglon, ...], motivo: str, *, remito: str | None = None,
                 aviso: str | None = None) -> dict[str, Any]:
        """Deja la propuesta pendiente en memoria y devuelve lo común a todas las propuestas."""
        ahora = self._reloj()
        propuesta = Propuesta(renglones=renglones, motivo=motivo, vence=ahora + self._ttl,
                              remito=remito, aviso=aviso)
        token = secrets.token_urlsafe(24)
        with self._candado:
            self._descartar_vencidas(ahora)
            self._pendientes[hash_token(token)] = propuesta
        return {
            "token": token,
            "vence": propuesta.vence.isoformat(timespec="seconds"),
            "vence_en_segundos": int(self._ttl.total_seconds()),
            "resumen": propuesta.resumen(),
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
                raise ErrorToken("El token venció (dura 5 minutos). No se aplicó nada; hacé la propuesta de nuevo.")
        if propuesta is None:
            raise ErrorToken("Token inexistente o ya usado. Hacé la propuesta de nuevo.")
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
            raise ErrorToken("Token inexistente o ya usado. Hacé la propuesta de nuevo.")
        if self._reloj() >= propuesta.vence:
            raise ErrorToken("El token venció (dura 5 minutos). No se aplicó nada; hacé la propuesta de nuevo.")

        fecha = self._reloj().isoformat(timespec="seconds")
        with conexion_escritura(self._ruta_db) as conexion:
            # Primero se revisan todos los renglones y después se escribe. Si algo
            # falla en el medio, la transacción deshace todo.
            self._verificar_stock(conexion, propuesta)
            movimientos = [
                self._aplicar_renglon(conexion, renglon, propuesta.motivo, fecha,
                                      clave if propuesta.remito is None else f"{clave}:{numero}")
                for numero, renglon in enumerate(propuesta.renglones, start=1)]

        if propuesta.remito is not None:
            return {
                "aplicado": True,
                "remito": propuesta.remito,
                "fecha": fecha,
                "renglones": [
                    {"sku": r.sku, "cantidad": r.cantidad,
                     "stock_anterior": r.stock_anterior, "stock_nuevo": r.stock_resultante}
                    for r in propuesta.renglones],
            }
        [renglon] = propuesta.renglones
        return {
            "aplicado": True,
            "movimiento_id": movimientos[0],
            "resumen": propuesta.resumen(),
            "sku": renglon.sku,
            "stock_anterior": renglon.stock_anterior,
            "stock_nuevo": renglon.stock_resultante,
            "fecha": fecha,
        }

    @staticmethod
    def _verificar_stock(conexion: sqlite3.Connection, propuesta: Propuesta) -> None:
        cambiados = []
        for renglon in propuesta.renglones:
            fila = conexion.execute(
                "SELECT stock FROM productos WHERE sku = ? LIMIT 1", (renglon.sku,)).fetchone()
            if fila is None:
                raise NoEncontrado(f"El SKU {renglon.sku} ya no existe. No se aplicó nada.")
            if fila["stock"] != renglon.stock_anterior:
                cambiados.append(f"{renglon.sku} (era {renglon.stock_anterior}, ahora es {fila['stock']})")
        if cambiados:
            raise ConflictoDeStock(
                f"El stock cambió desde la propuesta: {', '.join(cambiados)}. "
                "No se aplicó nada; hacé la propuesta de nuevo.")

    @staticmethod
    def _aplicar_renglon(conexion: sqlite3.Connection, renglon: Renglon, motivo: str, fecha: str,
                         token_hash: str) -> int | None:
        actualizado = conexion.execute(
            "UPDATE productos SET stock = ? WHERE sku = ? AND stock = ?",
            (renglon.stock_resultante, renglon.sku, renglon.stock_anterior))
        if actualizado.rowcount != 1:  # pragma: no cover - protegido por BEGIN IMMEDIATE
            raise ConflictoDeStock("No se pudo aplicar el cambio. No se modificó nada.")
        return conexion.execute(
            "INSERT INTO movimientos_stock (sku, cantidad, stock_anterior, stock_nuevo, motivo, fecha, token_hash) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (renglon.sku, renglon.cantidad, renglon.stock_anterior, renglon.stock_resultante,
             motivo, fecha, token_hash)).lastrowid
