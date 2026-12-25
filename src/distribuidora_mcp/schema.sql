-- Esquema de la distribuidora ficticia. Todos los importes van en centavos (INTEGER)
-- para evitar errores de redondeo con números de punto flotante.

CREATE TABLE IF NOT EXISTS productos (
    sku              TEXT PRIMARY KEY CHECK (length(sku) BETWEEN 3 AND 20),
    nombre           TEXT NOT NULL,
    categoria        TEXT NOT NULL,
    unidad           TEXT NOT NULL,
    precio_centavos  INTEGER NOT NULL CHECK (precio_centavos >= 0),
    stock            INTEGER NOT NULL CHECK (stock >= 0),
    stock_minimo     INTEGER NOT NULL DEFAULT 0 CHECK (stock_minimo >= 0)
);

CREATE TABLE IF NOT EXISTS clientes (
    id      INTEGER PRIMARY KEY,
    nombre  TEXT NOT NULL,
    ciudad  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pedidos (
    id          INTEGER PRIMARY KEY,
    cliente_id  INTEGER NOT NULL REFERENCES clientes(id),
    fecha       TEXT NOT NULL,  -- ISO 8601, AAAA-MM-DD
    estado      TEXT NOT NULL CHECK (estado IN (
                    'pendiente', 'confirmado', 'en_preparacion',
                    'enviado', 'entregado', 'cancelado'))
);

CREATE TABLE IF NOT EXISTS pedido_items (
    pedido_id        INTEGER NOT NULL REFERENCES pedidos(id),
    sku              TEXT NOT NULL REFERENCES productos(sku),
    cantidad         INTEGER NOT NULL CHECK (cantidad > 0),
    precio_centavos  INTEGER NOT NULL CHECK (precio_centavos >= 0),
    PRIMARY KEY (pedido_id, sku)
);

-- Cada ajuste confirmado deja una fila acá, y un remito una por renglón (con
-- token_hash = 'hash:renglón'). Una reversión guarda 'deshace:id', con el id del
-- movimiento que revierte. token_hash es único: ni el mismo token puede aplicarse
-- dos veces ni un movimiento deshacerse dos veces, aunque se pierda el estado en memoria.
CREATE TABLE IF NOT EXISTS movimientos_stock (
    id              INTEGER PRIMARY KEY,
    sku             TEXT NOT NULL REFERENCES productos(sku),
    cantidad        INTEGER NOT NULL CHECK (cantidad <> 0),
    stock_anterior  INTEGER NOT NULL,
    stock_nuevo     INTEGER NOT NULL CHECK (stock_nuevo >= 0),
    motivo          TEXT NOT NULL,
    fecha           TEXT NOT NULL,  -- ISO 8601 con hora, UTC
    token_hash      TEXT NOT NULL UNIQUE
);

-- Registro de cada llamada a herramienta, exitosa o fallida.
CREATE TABLE IF NOT EXISTS auditoria (
    id           INTEGER PRIMARY KEY,
    fecha        TEXT NOT NULL,     -- ISO 8601 con hora, UTC
    herramienta  TEXT NOT NULL,
    parametros   TEXT NOT NULL,     -- JSON
    resultado    TEXT NOT NULL,     -- JSON o mensaje de error
    ok           INTEGER NOT NULL CHECK (ok IN (0, 1))
);

CREATE INDEX IF NOT EXISTS idx_pedidos_estado_fecha ON pedidos (estado, fecha);
CREATE INDEX IF NOT EXISTS idx_pedidos_fecha ON pedidos (fecha);
CREATE INDEX IF NOT EXISTS idx_items_sku ON pedido_items (sku);
CREATE INDEX IF NOT EXISTS idx_auditoria_fecha ON auditoria (fecha);
