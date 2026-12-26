from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from distribuidora_mcp.cambios import Cambios, hash_token
from distribuidora_mcp.errores import (
    ConflictoDeStock, ErrorToken, ErrorValidacion, EscrituraDeshabilitada, NoEncontrado,
)


class RelojFalso:
    """Reloj controlable: los tests de vencimiento no necesitan esperar."""

    def __init__(self) -> None:
        self.ahora = datetime(2026, 6, 30, 10, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.ahora

    def avanzar(self, segundos: float) -> None:
        self.ahora += timedelta(seconds=segundos)


@pytest.fixture
def reloj() -> RelojFalso:
    return RelojFalso()


@pytest.fixture
def cambios(ruta_db: Path, reloj: RelojFalso) -> Cambios:
    return Cambios(ruta_db, escritura_habilitada=True, reloj=reloj)


def _stock(ruta: Path, sku: str) -> int:
    with sqlite3.connect(ruta) as conexion:
        return conexion.execute("SELECT stock FROM productos WHERE sku = ?", (sku,)).fetchone()[0]


def _movimientos(ruta: Path) -> list[tuple]:
    with sqlite3.connect(ruta) as conexion:
        return conexion.execute(
            "SELECT sku, cantidad, stock_anterior, stock_nuevo, motivo, token_hash FROM movimientos_stock").fetchall()


def _volcado(ruta: Path) -> list[str]:
    """Todo el contenido de la base, para comprobar que no cambió nada."""
    with sqlite3.connect(ruta) as conexion:
        return list(conexion.iterdump())


# --------------------------------------------------------------------- proponer
def test_proponer_no_escribe_nada(cambios: Cambios, ruta_db: Path) -> None:
    antes = _volcado(ruta_db)
    resultado = cambios.proponer_ajuste_stock("ALM-001", 30, "Ingreso de mercadería del proveedor")
    assert _volcado(ruta_db) == antes
    assert resultado["aplicado"] is False
    assert resultado["stock_actual"] == 420
    assert resultado["stock_resultante"] == 450
    assert resultado["vence_en_segundos"] == 300
    assert resultado["vence"] == "2026-06-30T10:05:00+00:00"
    assert "420 → 450" in resultado["resumen"]
    assert cambios.pendientes() == 1


def test_proponer_acepta_cantidad_negativa(cambios: Cambios) -> None:
    resultado = cambios.proponer_ajuste_stock("ALM-001", -20, "Mercadería vencida dada de baja")
    assert resultado["stock_resultante"] == 400


def test_proponer_rechaza_stock_resultante_negativo(cambios: Cambios) -> None:
    with pytest.raises(ConflictoDeStock, match="no puede ser negativo"):
        cambios.proponer_ajuste_stock("ALM-001", -421, "Baja por rotura en depósito")
    assert cambios.pendientes() == 0


@pytest.mark.parametrize("sku, cantidad, motivo", [
    ("ALM-001", 0, "Motivo válido"),
    ("ALM-001", 10, ""),
    ("ALM 001", 10, "Motivo válido"),
    ("ALM-001", 1.5, "Motivo válido"),
])
def test_proponer_valida_entradas(cambios: Cambios, sku: str, cantidad: object, motivo: str) -> None:
    with pytest.raises(ErrorValidacion):
        cambios.proponer_ajuste_stock(sku, cantidad, motivo)


def test_proponer_sku_inexistente(cambios: Cambios) -> None:
    with pytest.raises(NoEncontrado):
        cambios.proponer_ajuste_stock("XYZ-999", 5, "Ingreso de mercadería")


# -------------------------------------------------------------------- confirmar
def test_confirmar_aplica_y_registra_el_movimiento(cambios: Cambios, ruta_db: Path) -> None:
    token = cambios.proponer_ajuste_stock("ALM-001", -20, "Mercadería vencida dada de baja")["token"]
    resultado = cambios.confirmar_cambio(token)

    assert resultado["aplicado"] is True
    assert (resultado["stock_anterior"], resultado["stock_nuevo"]) == (420, 400)
    assert _stock(ruta_db, "ALM-001") == 400
    assert _movimientos(ruta_db) == [
        ("ALM-001", -20, 420, 400, "Mercadería vencida dada de baja", hash_token(token))]
    assert cambios.pendientes() == 0


def test_el_token_sirve_una_sola_vez(cambios: Cambios, ruta_db: Path) -> None:
    token = cambios.proponer_ajuste_stock("ALM-001", 10, "Ingreso de mercadería")["token"]
    cambios.confirmar_cambio(token)
    with pytest.raises(ErrorToken, match="ya usado"):
        cambios.confirmar_cambio(token)
    assert _stock(ruta_db, "ALM-001") == 430


def test_token_vigente_un_segundo_antes_de_vencer(cambios: Cambios, reloj: RelojFalso, ruta_db: Path) -> None:
    token = cambios.proponer_ajuste_stock("ALM-001", 10, "Ingreso de mercadería")["token"]
    reloj.avanzar(299)
    cambios.confirmar_cambio(token)
    assert _stock(ruta_db, "ALM-001") == 430


def test_token_vencido_no_aplica_nada(cambios: Cambios, reloj: RelojFalso, ruta_db: Path) -> None:
    token = cambios.proponer_ajuste_stock("ALM-001", 10, "Ingreso de mercadería")["token"]
    reloj.avanzar(300)
    with pytest.raises(ErrorToken, match="venció"):
        cambios.confirmar_cambio(token)
    assert _stock(ruta_db, "ALM-001") == 420
    assert _movimientos(ruta_db) == []
    # Y tampoco queda disponible para un segundo intento.
    with pytest.raises(ErrorToken, match="ya usado"):
        cambios.confirmar_cambio(token)


def test_las_propuestas_vencidas_se_descartan(cambios: Cambios, reloj: RelojFalso) -> None:
    cambios.proponer_ajuste_stock("ALM-001", 10, "Ingreso de mercadería")
    reloj.avanzar(301)
    cambios.proponer_ajuste_stock("ALM-002", 5, "Ingreso de mercadería")
    assert cambios.pendientes() == 1


def test_token_inventado(cambios: Cambios) -> None:
    with pytest.raises(ErrorToken):
        cambios.confirmar_cambio("x" * 32)


def test_token_con_formato_invalido(cambios: Cambios) -> None:
    with pytest.raises(ErrorValidacion):
        cambios.confirmar_cambio("abc")


def test_si_el_stock_cambio_desde_la_propuesta_no_aplica(cambios: Cambios, ruta_db: Path) -> None:
    primero = cambios.proponer_ajuste_stock("ALM-001", -400, "Despacho a sucursal")["token"]
    segundo = cambios.proponer_ajuste_stock("ALM-001", -100, "Despacho a otra sucursal")["token"]
    cambios.confirmar_cambio(primero)  # stock: 420 -> 20
    with pytest.raises(ConflictoDeStock, match="cambió desde la propuesta"):
        cambios.confirmar_cambio(segundo)  # habría quedado en -80
    assert _stock(ruta_db, "ALM-001") == 20
    assert len(_movimientos(ruta_db)) == 1


def test_el_token_no_queda_guardado_en_la_base(cambios: Cambios, ruta_db: Path) -> None:
    token = cambios.proponer_ajuste_stock("ALM-001", 10, "Ingreso de mercadería")["token"]
    cambios.confirmar_cambio(token)
    assert not any(token in linea for linea in _volcado(ruta_db))


# ------------------------------------------------------------- modo solo lectura
def test_modo_solo_lectura_rechaza_proponer_y_confirmar(ruta_db: Path) -> None:
    solo_lectura = Cambios(ruta_db, escritura_habilitada=False)
    antes = _volcado(ruta_db)
    with pytest.raises(EscrituraDeshabilitada, match="DISTRIBUIDORA_PERMITIR_ESCRITURA=si"):
        solo_lectura.proponer_ajuste_stock("ALM-001", 10, "Ingreso de mercadería")
    with pytest.raises(EscrituraDeshabilitada):
        solo_lectura.confirmar_cambio("x" * 32)
    assert solo_lectura.pendientes() == 0
    assert _volcado(ruta_db) == antes


# ---------------------------------------------------------------------- remitos
REMITO = [{"sku": "ALM-012", "cantidad": 200}, {"sku": "CON-001", "cantidad": 20}, {"sku": "ALM-001", "cantidad": 30}]
STOCK_INICIAL = {"ALM-012": 0, "CON-001": 880, "ALM-001": 420}


def _stocks(ruta: Path) -> dict[str, int]:
    return {sku: _stock(ruta, sku) for sku in STOCK_INICIAL}


def test_proponer_remito_no_escribe_y_muestra_todos_los_renglones(cambios: Cambios, ruta_db: Path) -> None:
    antes = _volcado(ruta_db)
    resultado = cambios.proponer_remito("4512", REMITO)
    assert _volcado(ruta_db) == antes
    assert (resultado["remito"], resultado["aplicado"], resultado["aviso"]) == ("4512", False, None)
    for esperado in ("Remito 4512, 3 producto(s)", "0 → 200", "880 → 900", "420 → 450"):
        assert esperado in resultado["resumen"]
    assert cambios.pendientes() == 1  # un solo token para todo el remito


def test_confirmar_remito_aplica_todos_los_renglones(cambios: Cambios, ruta_db: Path) -> None:
    token = cambios.proponer_remito("4512", REMITO)["token"]
    resultado = cambios.confirmar_cambio(token)

    assert resultado["aplicado"] is True
    assert [(r["sku"], r["stock_nuevo"]) for r in resultado["renglones"]] == [
        ("ALM-012", 200), ("CON-001", 900), ("ALM-001", 450)]
    assert _stocks(ruta_db) == {"ALM-012": 200, "CON-001": 900, "ALM-001": 450}
    clave = hash_token(token)
    assert _movimientos(ruta_db) == [
        ("ALM-012", 200, 0, 200, "Ingreso remito 4512", f"{clave}:1"),
        ("CON-001", 20, 880, 900, "Ingreso remito 4512", f"{clave}:2"),
        ("ALM-001", 30, 420, 450, "Ingreso remito 4512", f"{clave}:3")]
    with pytest.raises(ErrorToken, match="ya usado"):
        cambios.confirmar_cambio(token)


def test_remito_de_un_solo_renglon(cambios: Cambios, ruta_db: Path) -> None:
    cambios.confirmar_cambio(cambios.proponer_remito("4512", REMITO[:1])["token"])
    assert _stock(ruta_db, "ALM-012") == 200


def test_si_cambio_el_stock_de_un_renglon_no_se_aplica_ninguno(cambios: Cambios, ruta_db: Path) -> None:
    remito = cambios.proponer_remito("4512", REMITO)["token"]
    cambios.confirmar_cambio(cambios.proponer_ajuste_stock("ALM-001", -5, "Paquetes rotos")["token"])
    with pytest.raises(ConflictoDeStock, match=r"ALM-001 \(era 420, ahora es 415\)"):
        cambios.confirmar_cambio(remito)
    assert _stocks(ruta_db) == {**STOCK_INICIAL, "ALM-001": 415}
    assert len(_movimientos(ruta_db)) == 1
    with pytest.raises(ErrorToken, match="ya usado"):
        cambios.confirmar_cambio(remito)


def test_si_falla_un_renglon_a_mitad_de_camino_se_deshace_todo(cambios: Cambios, ruta_db: Path) -> None:
    """La base rechaza el segundo renglón cuando el primero ya se escribió."""
    token = cambios.proponer_remito("4512", REMITO)["token"]
    with sqlite3.connect(ruta_db) as conexion:
        conexion.execute(
            "INSERT INTO movimientos_stock (sku, cantidad, stock_anterior, stock_nuevo, motivo, fecha, token_hash) "
            "VALUES ('LAC-001', 1, 1, 2, 'Ocupa el hash', '2026-06-30', ?)", (f"{hash_token(token)}:2",))
    with pytest.raises(sqlite3.IntegrityError):
        cambios.confirmar_cambio(token)
    assert _stocks(ruta_db) == STOCK_INICIAL
    assert [m[0] for m in _movimientos(ruta_db)] == ["LAC-001"]


def test_remito_vencido_no_aplica_nada(cambios: Cambios, reloj: RelojFalso, ruta_db: Path) -> None:
    token = cambios.proponer_remito("4512", REMITO)["token"]
    reloj.avanzar(300)
    with pytest.raises(ErrorToken, match="venció"):
        cambios.confirmar_cambio(token)
    assert _stocks(ruta_db) == STOCK_INICIAL


def test_remito_informa_todos_los_sku_que_no_existen(cambios: Cambios) -> None:
    renglones = [REMITO[0], {"sku": "XYZ-998", "cantidad": 1}, REMITO[1], {"sku": "XYZ-999", "cantidad": 1}]
    with pytest.raises(NoEncontrado, match="XYZ-998, XYZ-999"):
        cambios.proponer_remito("4512", renglones)
    assert cambios.pendientes() == 0


def test_avisa_si_el_remito_ya_se_habia_cargado(cambios: Cambios) -> None:
    cambios.confirmar_cambio(cambios.proponer_remito("4512", REMITO)["token"])
    repetido = cambios.proponer_remito("4512", REMITO)
    assert "ya hay un ingreso registrado con el remito 4512 (2026-06-30)" in repetido["aviso"]
    assert repetido["aviso"] in repetido["resumen"]  # así también aparece en el cuadro
    assert cambios.proponer_remito("4513", REMITO)["aviso"] is None


def test_remito_en_modo_solo_lectura(ruta_db: Path) -> None:
    with pytest.raises(EscrituraDeshabilitada):
        Cambios(ruta_db, escritura_habilitada=False).proponer_remito("4512", REMITO)


# --------------------------------------------------------------------- deshacer
def _aplicar(cambios: Cambios, propuesta: dict) -> dict:
    return cambios.confirmar_cambio(propuesta["token"])


def _ajustar(cambios: Cambios, sku: str, cantidad: int, motivo: str = "Ingreso remito 4512") -> int:
    return _aplicar(cambios, cambios.proponer_ajuste_stock(sku, cantidad, motivo))["movimiento_id"]


def test_proponer_deshacer_no_escribe_y_muestra_que_se_revierte(cambios: Cambios, ruta_db: Path) -> None:
    movimiento = _ajustar(cambios, "ALM-001", 30)
    antes = _volcado(ruta_db)
    resultado = cambios.proponer_deshacer(movimiento)
    assert _volcado(ruta_db) == antes
    assert resultado["aplicado"] is False
    for esperado in ("DESHACER", "2026-06-30", "Ingreso remito 4512", f"Movimiento {movimiento},", "450 → 420"):
        assert esperado in resultado["resumen"]


@pytest.mark.parametrize("cantidad", [30, -30])
def test_deshacer_agrega_el_movimiento_contrario(cambios: Cambios, ruta_db: Path, cantidad: int) -> None:
    movimiento = _ajustar(cambios, "ALM-001", cantidad)
    original = _movimientos(ruta_db)
    resultado = _aplicar(cambios, cambios.proponer_deshacer(movimiento))

    assert (resultado["aplicado"], resultado["deshecho"]) == (True, True)
    assert _stock(ruta_db, "ALM-001") == 420
    # El original queda tal cual: se agrega una fila, no se borra ni se edita nada.
    assert _movimientos(ruta_db) == [
        *original,
        ("ALM-001", -cantidad, 420 + cantidad, 420,
         f"Deshace el movimiento {movimiento}: Ingreso remito 4512", f"deshace:{movimiento}")]


def test_deshacer_parte_del_stock_de_ahora(cambios: Cambios, ruta_db: Path) -> None:
    movimiento = _ajustar(cambios, "ALM-001", 30)  # 420 -> 450
    _ajustar(cambios, "ALM-001", -100, "Despacho a sucursal")  # 450 -> 350
    _aplicar(cambios, cambios.proponer_deshacer(movimiento))
    assert _stock(ruta_db, "ALM-001") == 320  # no vuelve a 420: el despacho sigue valiendo


def test_no_se_deshace_si_el_stock_quedaria_negativo(cambios: Cambios, ruta_db: Path) -> None:
    movimiento = _ajustar(cambios, "ALM-012", 200)  # 0 -> 200
    _ajustar(cambios, "ALM-012", -50, "Despacho a sucursal")
    with pytest.raises(ConflictoDeStock, match=r"ALM-012 \(hay 150 y habría que restar 200\)"):
        cambios.proponer_deshacer(movimiento)
    assert _stock(ruta_db, "ALM-012") == 150
    assert cambios.pendientes() == 0


def test_no_se_deshace_dos_veces(cambios: Cambios, ruta_db: Path) -> None:
    movimiento = _ajustar(cambios, "ALM-001", 30)
    _aplicar(cambios, cambios.proponer_deshacer(movimiento))
    with pytest.raises(ConflictoDeStock, match="ya se deshizo el 2026-06-30"):
        cambios.proponer_deshacer(movimiento)
    assert _stock(ruta_db, "ALM-001") == 420


def test_dos_propuestas_para_deshacer_lo_mismo(cambios: Cambios, ruta_db: Path) -> None:
    movimiento = _ajustar(cambios, "ALM-001", 30)
    primera, segunda = cambios.proponer_deshacer(movimiento), cambios.proponer_deshacer(movimiento)
    _aplicar(cambios, primera)
    _ajustar(cambios, "ALM-001", 30)  # el stock vuelve a coincidir con el de la segunda propuesta
    with pytest.raises(ConflictoDeStock, match="ya se deshizo"):
        _aplicar(cambios, segunda)
    assert _stock(ruta_db, "ALM-001") == 450


def test_una_reversion_no_se_deshace(cambios: Cambios) -> None:
    movimiento = _ajustar(cambios, "ALM-001", 30)
    [reversion] = _aplicar(cambios, cambios.proponer_deshacer(movimiento))["renglones"]
    with pytest.raises(ErrorValidacion, match="ya es una reversión"):
        cambios.proponer_deshacer(reversion["movimiento_id"])


def test_deshacer_un_renglon_deshace_el_remito_entero(cambios: Cambios, ruta_db: Path) -> None:
    _ajustar(cambios, "CON-001", 5, "Ajuste que no es del remito")
    remito = _aplicar(cambios, cambios.proponer_remito("4512", REMITO))
    propuesta = cambios.proponer_deshacer(remito["renglones"][1]["movimiento_id"])
    assert [r["sku"] for r in propuesta["renglones"]] == ["ALM-012", "CON-001", "ALM-001"]
    _aplicar(cambios, propuesta)

    assert _stocks(ruta_db) == {**STOCK_INICIAL, "CON-001": 885}
    for renglon in remito["renglones"]:
        with pytest.raises(ConflictoDeStock, match="ya se deshizo"):
            cambios.proponer_deshacer(renglon["movimiento_id"])


def test_si_un_renglon_quedaria_negativo_no_se_deshace_el_remito(cambios: Cambios, ruta_db: Path) -> None:
    remito = _aplicar(cambios, cambios.proponer_remito("4512", REMITO))
    _ajustar(cambios, "ALM-012", -1, "Paquete roto")
    with pytest.raises(ConflictoDeStock, match="ALM-012"):
        cambios.proponer_deshacer(remito["renglones"][2]["movimiento_id"])
    assert _stocks(ruta_db) == {"ALM-012": 199, "CON-001": 900, "ALM-001": 450}


def test_un_remito_deshecho_se_puede_volver_a_cargar_sin_aviso(cambios: Cambios) -> None:
    remito = _aplicar(cambios, cambios.proponer_remito("4512", REMITO))
    _aplicar(cambios, cambios.proponer_deshacer(remito["renglones"][0]["movimiento_id"]))
    assert cambios.proponer_remito("4512", REMITO)["aviso"] is None


def test_si_cambio_el_stock_desde_la_propuesta_no_se_deshace(cambios: Cambios, ruta_db: Path) -> None:
    movimiento = _ajustar(cambios, "ALM-001", 30)
    propuesta = cambios.proponer_deshacer(movimiento)
    _ajustar(cambios, "ALM-001", -5, "Paquetes rotos")
    with pytest.raises(ConflictoDeStock, match="cambió desde la propuesta"):
        _aplicar(cambios, propuesta)
    assert _stock(ruta_db, "ALM-001") == 445


def test_deshacer_un_movimiento_que_no_existe(cambios: Cambios) -> None:
    with pytest.raises(NoEncontrado, match="No existe el movimiento 999"):
        cambios.proponer_deshacer(999)


@pytest.mark.parametrize("valor", [0, -1, True, "1", 1.0, None, 2**63])
def test_deshacer_valida_el_numero(cambios: Cambios, valor: object) -> None:
    with pytest.raises(ErrorValidacion):
        cambios.proponer_deshacer(valor)


def test_deshacer_en_modo_solo_lectura(ruta_db: Path) -> None:
    with pytest.raises(EscrituraDeshabilitada):
        Cambios(ruta_db, escritura_habilitada=False).proponer_deshacer(1)
