"""Errores de negocio. El servidor los convierte en errores de herramienta MCP
con un mensaje pensado para que el modelo lo lea y se lo explique al usuario."""


class ErrorDeNegocio(Exception):
    """Base de los errores esperables (no son fallas del programa)."""


class ErrorValidacion(ErrorDeNegocio):
    """Un parámetro no cumple las reglas."""


class NoEncontrado(ErrorDeNegocio):
    """El SKU o registro pedido no existe."""


class EscrituraDeshabilitada(ErrorDeNegocio):
    """El servidor está en modo solo lectura."""


class ErrorToken(ErrorDeNegocio):
    """El token de confirmación es inválido, venció o ya se usó."""


class ConflictoDeStock(ErrorDeNegocio):
    """El cambio dejaría el stock negativo o el stock cambió desde la propuesta."""
