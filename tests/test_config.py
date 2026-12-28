"""Lectura de la configuración desde variables de entorno."""

from __future__ import annotations

import pytest

from distribuidora_mcp.config import cargar_config


def test_por_defecto_es_solo_lectura_y_el_cuadro_es_opcional() -> None:
    config = cargar_config({})
    assert (config.escritura_habilitada, config.exigir_cuadro) == (False, False)


@pytest.mark.parametrize("valor, habilitada", [("si", True), ("SI", False), ("true", False), ("1", False), ("", False)])
def test_solo_el_valor_exacto_habilita_la_escritura(valor: str, habilitada: bool) -> None:
    assert cargar_config({"DISTRIBUIDORA_PERMITIR_ESCRITURA": valor}).escritura_habilitada is habilitada


@pytest.mark.parametrize("valor, exigido", [
    ("", False), ("no", False), ("NO", False), (" no ", False),
    ("si", True), ("SI", True), ("sí", True), ("true", True), ("1", True), ("sii", True),
])
def test_ante_la_duda_el_cuadro_es_obligatorio(valor: str, exigido: bool) -> None:
    """Protege, así que un valor mal escrito no puede dejarla apagada en silencio."""
    assert cargar_config({"DISTRIBUIDORA_EXIGIR_CUADRO": valor}).exigir_cuadro is exigido
