"""Generador de la base de ejemplo con datos 100% inventados.

Los nombres de productos son genéricos (sin marcas) y los clientes son
comercios imaginarios. La generación es determinística: la misma semilla y la
misma fecha de corte producen exactamente la misma base.
"""

from __future__ import annotations

import random
import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from distribuidora_mcp.db import crear_esquema

# (sku, nombre, categoría, unidad, precio en pesos, stock, stock mínimo)
PRODUCTOS: list[tuple[str, str, str, str, int, int, int]] = [
    ("ALM-001", "Aceite de girasol 1,5 L", "Almacén", "botella", 2850, 420, 100),
    ("ALM-002", "Aceite de oliva 500 ml", "Almacén", "botella", 7900, 64, 40),
    ("ALM-003", "Harina 000 1 kg", "Almacén", "paquete", 980, 900, 200),
    ("ALM-004", "Harina leudante 1 kg", "Almacén", "paquete", 1250, 310, 120),
    ("ALM-005", "Arroz largo fino 1 kg", "Almacén", "paquete", 1680, 540, 150),
    ("ALM-006", "Arroz integral 1 kg", "Almacén", "paquete", 2100, 35, 60),
    ("ALM-007", "Fideos tallarines 500 g", "Almacén", "paquete", 890, 760, 200),
    ("ALM-008", "Fideos mostachol 500 g", "Almacén", "paquete", 890, 680, 200),
    ("ALM-009", "Azúcar común 1 kg", "Almacén", "paquete", 1150, 820, 250),
    ("ALM-010", "Yerba mate 1 kg", "Almacén", "paquete", 4300, 610, 180),
    ("ALM-011", "Sal fina 500 g", "Almacén", "paquete", 520, 450, 100),
    ("ALM-012", "Polenta instantánea 500 g", "Almacén", "paquete", 760, 0, 80),
    ("ALM-013", "Lentejas secas 500 g", "Almacén", "paquete", 1390, 210, 60),
    ("ALM-014", "Garbanzos secos 500 g", "Almacén", "paquete", 1490, 140, 60),
    ("ALM-015", "Café molido 500 g", "Almacén", "paquete", 6200, 95, 50),
    ("ALM-016", "Té en saquitos x50", "Almacén", "caja", 1100, 330, 80),
    ("ALM-017", "Cacao en polvo 360 g", "Almacén", "paquete", 2450, 120, 50),
    ("ALM-018", "Galletitas de agua 300 g", "Almacén", "paquete", 980, 640, 150),
    ("ALM-019", "Galletitas dulces surtidas 400 g", "Almacén", "paquete", 1650, 18, 100),
    ("ALM-020", "Vinagre de alcohol 1 L", "Almacén", "botella", 690, 260, 60),
    ("CON-001", "Tomate triturado 520 g", "Conservas", "lata", 980, 880, 200),
    ("CON-002", "Arvejas en lata 300 g", "Conservas", "lata", 720, 410, 100),
    ("CON-003", "Choclo en granos 300 g", "Conservas", "lata", 890, 380, 100),
    ("CON-004", "Atún al natural 170 g", "Conservas", "lata", 2350, 290, 120),
    ("CON-005", "Durazno en almíbar 820 g", "Conservas", "lata", 2650, 150, 60),
    ("CON-006", "Lentejas en lata 300 g", "Conservas", "lata", 850, 12, 50),
    ("CON-007", "Mermelada de frutilla 454 g", "Conservas", "frasco", 2100, 175, 60),
    ("CON-008", "Dulce de leche 400 g", "Conservas", "pote", 2300, 260, 100),
    ("CON-009", "Aceitunas verdes 200 g", "Conservas", "frasco", 1800, 90, 40),
    ("CON-010", "Puré de tomate 520 g", "Conservas", "caja", 790, 520, 150),
    ("LAC-001", "Leche entera 1 L", "Lácteos", "caja", 1290, 1150, 400),
    ("LAC-002", "Leche descremada 1 L", "Lácteos", "caja", 1290, 610, 250),
    ("LAC-003", "Yogur bebible frutilla 1 L", "Lácteos", "botella", 1950, 230, 100),
    ("LAC-004", "Queso cremoso 1 kg", "Lácteos", "horma", 8900, 75, 40),
    ("LAC-005", "Queso rallado 150 g", "Lácteos", "sobre", 2150, 160, 60),
    ("LAC-006", "Manteca 200 g", "Lácteos", "pan", 2450, 210, 80),
    ("LAC-007", "Crema de leche 360 ml", "Lácteos", "pote", 2700, 0, 40),
    ("LAC-008", "Queso untable 290 g", "Lácteos", "pote", 2550, 140, 60),
    ("BEB-001", "Agua mineral sin gas 2 L", "Bebidas", "botella", 950, 1300, 300),
    ("BEB-002", "Agua con gas 1,5 L", "Bebidas", "botella", 980, 480, 150),
    ("BEB-003", "Gaseosa cola 2,25 L", "Bebidas", "botella", 2600, 720, 200),
    ("BEB-004", "Gaseosa lima-limón 2,25 L", "Bebidas", "botella", 2500, 390, 150),
    ("BEB-005", "Jugo de naranja 1 L", "Bebidas", "caja", 1400, 280, 100),
    ("BEB-006", "Agua saborizada pomelo 1,5 L", "Bebidas", "botella", 1350, 45, 80),
    ("BEB-007", "Soda en sifón 2 L", "Bebidas", "botella", 900, 200, 60),
    ("BEB-008", "Jugo en polvo naranja x18", "Bebidas", "caja", 3200, 110, 40),
    ("CON-011", "Salsa de tomate lista 340 g", "Conservas", "frasco", 1450, 230, 80),
    ("CON-012", "Mayonesa 475 g", "Conservas", "sachet", 1950, 340, 100),
    ("CON-013", "Mostaza 250 g", "Conservas", "sachet", 950, 160, 50),
    ("CON-014", "Kétchup 250 g", "Conservas", "sachet", 1050, 150, 50),
    ("PAN-001", "Pan lactal blanco 550 g", "Panificados", "paquete", 2600, 140, 60),
    ("PAN-002", "Pan rallado 500 g", "Panificados", "paquete", 1150, 210, 60),
    ("PAN-003", "Tapas para empanadas x12", "Panificados", "paquete", 1700, 95, 50),
    ("PAN-004", "Prepizza x2", "Panificados", "paquete", 2200, 30, 40),
    ("PAN-005", "Tostadas de arroz 150 g", "Panificados", "paquete", 1350, 120, 40),
    ("CON-015", "Caldo de verdura x12", "Conservas", "caja", 1250, 300, 80),
    ("ALM-021", "Avena arrollada 400 g", "Almacén", "paquete", 1450, 260, 80),
    ("ALM-022", "Copos de maíz 300 g", "Almacén", "paquete", 2300, 115, 50),
    ("ALM-023", "Edulcorante líquido 200 ml", "Almacén", "frasco", 1900, 70, 30),
    ("ALM-024", "Fécula de maíz 500 g", "Almacén", "paquete", 1350, 190, 50),
]

# Comercios imaginarios.
CLIENTES: list[tuple[str, str]] = [
    ("Almacén El Ceibo", "Rosario"),
    ("Autoservicio La Ruta 9", "Córdoba"),
    ("Despensa Doña Elvira", "Mendoza"),
    ("Mercadito Los Tilos", "La Plata"),
    ("Kiosco y Almacén Sol de Mayo", "Santa Fe"),
    ("Supermercado Barrio Norte", "Tucumán"),
    ("Proveeduría Club Atlético Unión Vecinal", "Paraná"),
    ("Almacén de Ramos Generales La Estación", "Río Cuarto"),
    ("Minimercado Las Acacias", "Neuquén"),
    ("Comedor Escolar Los Horneros", "Salta"),
    ("Restaurante El Fogón del Puerto", "Mar del Plata"),
    ("Panadería La Espiga Dorada", "Bahía Blanca"),
    ("Despensa El Trébol", "San Juan"),
    ("Autoservicio Pampa Sur", "Santa Rosa"),
    ("Hotel Sierras Azules", "Villa Carlos Paz"),
]

ESTADOS_RECIENTES = ["pendiente", "confirmado", "en_preparacion", "enviado"]


@dataclass(frozen=True)
class ResumenBase:
    productos: int
    clientes: int
    pedidos: int
    items: int
    desde: date
    hasta: date


def _estado_para(dias_atras: int, azar: random.Random) -> str:
    """Los pedidos viejos están casi todos entregados; los recientes, en curso."""
    if azar.random() < 0.06:
        return "cancelado"
    if dias_atras <= 2:
        return azar.choice(["pendiente", "pendiente", "confirmado"])
    if dias_atras <= 7:
        return azar.choice(ESTADOS_RECIENTES)
    if dias_atras <= 14:
        return azar.choice(["enviado", "entregado", "entregado"])
    return "entregado"


def poblar(conexion: sqlite3.Connection, *, hasta: date, semilla: int = 42,
           cantidad_pedidos: int = 300, dias: int = 180) -> ResumenBase:
    azar = random.Random(semilla)
    crear_esquema(conexion)

    conexion.executemany(
        "INSERT INTO productos (sku, nombre, categoria, unidad, precio_centavos, stock, stock_minimo) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [(sku, nombre, cat, unidad, precio * 100, stock, minimo)
         for sku, nombre, cat, unidad, precio, stock, minimo in PRODUCTOS],
    )
    conexion.executemany(
        "INSERT INTO clientes (id, nombre, ciudad) VALUES (?, ?, ?)",
        [(i, nombre, ciudad) for i, (nombre, ciudad) in enumerate(CLIENTES, start=1)],
    )

    precios = {sku: precio * 100 for sku, _, _, _, precio, _, _ in PRODUCTOS}
    skus = list(precios)
    desde = hasta - timedelta(days=dias - 1)

    pedidos = []
    items = []
    fechas = sorted(azar.randint(0, dias - 1) for _ in range(cantidad_pedidos))
    for pedido_id, offset in enumerate(fechas, start=1):
        fecha = desde + timedelta(days=offset)
        dias_atras = (hasta - fecha).days
        cliente_id = azar.randint(1, len(CLIENTES))
        pedidos.append((pedido_id, cliente_id, fecha.isoformat(), _estado_para(dias_atras, azar)))
        for sku in azar.sample(skus, azar.randint(1, 6)):
            items.append((pedido_id, sku, azar.choice([6, 12, 12, 24, 24, 36, 48]), precios[sku]))

    conexion.executemany(
        "INSERT INTO pedidos (id, cliente_id, fecha, estado) VALUES (?, ?, ?, ?)", pedidos)
    conexion.executemany(
        "INSERT INTO pedido_items (pedido_id, sku, cantidad, precio_centavos) VALUES (?, ?, ?, ?)",
        items)
    conexion.commit()

    return ResumenBase(
        productos=len(PRODUCTOS), clientes=len(CLIENTES), pedidos=len(pedidos),
        items=len(items), desde=desde, hasta=hasta,
    )


def crear_base(ruta: Path, *, hasta: date | None = None, semilla: int = 42,
               forzar: bool = False) -> ResumenBase:
    """Crea el archivo de base de datos. Si ya existe, exige `forzar=True`."""
    if ruta.exists():
        if not forzar:
            raise FileExistsError(f"Ya existe {ruta}. Usá --forzar para recrearla.")
        ruta.unlink()
    ruta.parent.mkdir(parents=True, exist_ok=True)
    conexion = sqlite3.connect(ruta)
    try:
        return poblar(conexion, hasta=hasta or date.today(), semilla=semilla)
    finally:
        conexion.close()
