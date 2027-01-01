# distribuidora-mcp

[![tests](https://github.com/piterramon33/distribuidora-mcp/actions/workflows/tests.yml/badge.svg)](https://github.com/piterramon33/distribuidora-mcp/actions/workflows/tests.yml)

**Español** · [English](README.en.md)

Servidor [MCP](https://modelcontextprotocol.io) para una **distribuidora de alimentos ficticia**. Le permite a Claude (Claude Desktop y Claude Code) consultar stock, pedidos y ventas en lenguaje natural, y ajustar stock **solo con doble confirmación** y solo si la escritura está habilitada.

> Todos los datos son inventados: productos genéricos sin marcas, comercios imaginarios y pedidos generados al azar con semilla fija.

![Demo en tres pantallas: se propone un remito de tres productos, el servidor pide la confirmación con el resumen de los cambios y, una vez aprobado, el stock queda actualizado](docs/demo-remito.gif)

*Corrida real del servidor con los datos de ejemplo, manejada por un cliente de prueba ([`scripts/generar_demo.py`](scripts/generar_demo.py)), que también manda la aprobación. En Claude, el modelo elige las herramientas, el cuadro lo dibuja la aplicación y lo contesta la persona.*

## Qué puede hacer

| Herramienta | Tipo | Qué hace |
|---|---|---|
| `buscar_producto(texto)` | lectura | Busca por nombre, SKU o categoría, sin importar acentos ni mayúsculas. Máximo 20 resultados. |
| `stock_producto(sku)` | lectura | Stock actual, stock mínimo, lo comprometido en pedidos que todavía no salieron y lo disponible. |
| `productos_a_reponer(limite)` | lectura | Qué hay que comprar: productos cuyo disponible (stock menos lo comprometido) no llega al mínimo, del más urgente al menos urgente y con una cantidad sugerida. `limite` entre 1 y 100, por defecto 20. |
| `pedidos_por_estado(estado, limite)` | lectura | Pedidos de un estado, del más reciente al más antiguo. `limite` entre 1 y 100, por defecto 20. |
| `ventas_por_periodo(desde, hasta)` | lectura | Ventas agrupadas por producto entre dos fechas (máximo 366 días). |
| `proponer_ajuste_stock(sku, cantidad, motivo)` | escritura, paso 1 | Calcula el cambio y devuelve un resumen y un token válido por 5 minutos. **No modifica stock ni pedidos**: lo único que escribe es su fila de auditoría. |
| `proponer_remito(numero, renglones)` | escritura, paso 1 | Lo mismo para un remito con varios productos: entre 1 y 20 renglones con `sku` y `cantidad`, y un solo token para todos. Avisa si ese número ya se cargó con esta herramienta; no detecta uno cargado como ajuste suelto con otro motivo. |
| `proponer_deshacer(movimiento_id)` | escritura, paso 1 | Lo mismo para revertir un ajuste cargado por error. Si vino en un remito, revierte el remito entero. |
| `confirmar_cambio(token)` | escritura, paso 2 | Aplica el cambio propuesto (ajuste, remito o reversión) y lo registra. Si el cliente lo soporta, antes le muestra al usuario un cuadro de confirmación. El token sirve una sola vez. |

Los estados de pedido son `pendiente`, `confirmado`, `en_preparacion`, `enviado`, `entregado` y `cancelado`. Para las ventas cuentan todos menos `pendiente` y `cancelado`.

La cantidad sugerida de `productos_a_reponer` lleva el disponible al doble del stock mínimo. Es una regla simple: no mira la velocidad de venta ni las compras que ya estén en camino.

`cantidad` es una diferencia: `+200` registra un ingreso de mercadería y `-15` una baja. Se rechazan el 0 y cualquier ajuste que deje el stock por debajo de cero. En un remito las cantidades son siempre positivas y no se puede repetir un producto.

Deshacer no borra nada: agrega el movimiento contrario, a partir del stock de ese momento. Cada movimiento se deshace una sola vez, una reversión no se puede deshacer, y se rechaza si algún stock quedaría negativo. El `movimiento_id` lo devuelve `confirmar_cambio`, y `stock_producto` muestra el del último ajuste de cada producto. No hay una herramienta que liste los movimientos anteriores.

## Seguridad

- **Solo lectura por defecto.** La escritura se habilita únicamente con `DISTRIBUIDORA_PERMITIR_ESCRITURA=si`, exactamente así. Cualquier otro valor, o la variable sin definir, deja el servidor en solo lectura, y las cuatro herramientas de escritura rechazan la llamada con un mensaje que explica cómo habilitarla.
- **Doble confirmación.**
  - `proponer_ajuste_stock`, `proponer_remito` y `proponer_deshacer` no tocan ninguna tabla del negocio: la propuesta queda en memoria y el token se guarda solo como hash SHA-256. Lo único que dejan en la base es su fila de auditoría.
  - Si el cliente soporta [elicitation](https://modelcontextprotocol.io/specification/2025-11-25/client/elicitation), `confirmar_cambio` le pide la aprobación al usuario con un cuadro que muestra el resumen. Si la persona rechaza, cancela o no marca la casilla, no se aplica nada y el token se anula.
  - Con `DISTRIBUIDORA_EXIGIR_CUADRO=si`, ese cuadro es obligatorio: si el cliente no lo puede mostrar, `confirmar_cambio` rechaza el cambio. Viene desactivado, porque con él no se puede modificar el stock desde un cliente sin elicitation.
  - **Antes de activarlo, comprobá que tu cliente muestre el cuadro.** En las pruebas con Claude Code apareció una vez, pero no en cinco confirmaciones posteriores, hechas en sesiones que se habían cortado y retomado; no se determinó la causa. Para saberlo, confirmá un ajuste de prueba y mirá el campo `aprobacion` del resultado: `cuadro_de_confirmacion` o `solo_token`.
  - Cada token sirve para un solo intento: aplicado, rechazado, vencido o en conflicto, no vuelve a servir.
  - Si el stock cambió desde la propuesta, no se aplica nada y hay que proponer de nuevo.
  - El cambio de stock y el registro en `movimientos_stock` se hacen en la misma transacción.
  - Un remito se aplica entero o no se aplica: si falla un renglón, no se carga ninguno. Lo mismo al deshacerlo.
- **Auditoría de cada llamada.** La tabla `auditoria` guarda herramienta, parámetros, resultado, si salió bien y fecha en UTC. Incluye las llamadas que fallan: validación, modo solo lectura, token vencido, argumentos de tipo incorrecto y herramientas inexistentes. El token nunca se guarda, ni en los parámetros ni en el resultado. En los cambios aplicados, el campo `aprobacion` del resultado dice si la persona aprobó en el cuadro (`cuadro_de_confirmacion`) o si el cliente no lo soporta y alcanzó con el token (`solo_token`).
- **Nada de SQL libre.** Todas las consultas son fijas y parametrizadas, con `LIMIT`. Las herramientas de lectura usan una conexión de SQLite abierta en modo `ro` y con `PRAGMA query_only`, así que no pueden escribir aunque quisieran.
- **Validación de entradas:** fechas `AAAA-MM-DD` reales, períodos ordenados, estados permitidos, SKU con formato, cantidades enteras distintas de cero, límites entre 1 y 100, y `%` y `_` escapados en las búsquedas.

**Límite honesto:** un servidor MCP no puede comprobar que un humano aprobó un cambio. El token garantiza que lo que se confirma es exactamente lo que se propuso y que vence a los 5 minutos. El cuadro de confirmación saca al modelo del medio, pero lo muestra y lo contesta el cliente: uno que responda solo lo saltearía, incluso con el cuadro obligatorio. Si el cliente no soporta elicitation y el cuadro no es obligatorio, la aprobación humana depende de otras tres cosas:

- el cliente, porque Claude Desktop y Claude Code piden permiso antes de ejecutar cada herramienta;
- la descripción de la herramienta, que le indica al modelo que pregunte;
- la anotación `destructiveHint` en `confirmar_cambio`.

No aprueben `confirmar_cambio` de forma permanente ("Allow always") si quieren mantener ese control.

## Instalación (Windows, PowerShell)

Requisitos: Python 3.11 o superior y [uv](https://docs.astral.sh/uv/), que es lo recomendado.

```powershell
git clone https://github.com/piterramon33/distribuidora-mcp.git
```

```powershell
cd distribuidora-mcp
```

```powershell
uv sync
```

```powershell
uv run python scripts/crear_base_ejemplo.py
```

```powershell
uv run pytest
```

El script crea `datos\distribuidora.db` con 60 productos, 15 clientes y 300 pedidos de los últimos 180 días. Acepta estas opciones:

- `--forzar`: recrea la base si ya existe.
- `--hasta 2026-06-30`: fija la fecha del último pedido.
- `--ruta`: la crea en otra ubicación.

<details>
<summary>Sin uv, con pip</summary>

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e . pytest
python scripts\crear_base_ejemplo.py
pytest
```

En la configuración de los clientes, usá entonces `C:\\ruta\\a\\distribuidora-mcp\\.venv\\Scripts\\python.exe` como `command` y `["-m", "distribuidora_mcp"]` como `args`.
</details>

### Variables de entorno

| Variable | Por defecto | Uso |
|---|---|---|
| `DISTRIBUIDORA_DB` | `datos\distribuidora.db` dentro del repo | Ruta de la base SQLite. |
| `DISTRIBUIDORA_PERMITIR_ESCRITURA` | sin definir, o sea solo lectura | Con el valor exacto `si` se habilitan los ajustes de stock. |
| `DISTRIBUIDORA_EXIGIR_CUADRO` | sin definir, o sea opcional | Con `si`, solo se aplican los cambios aprobados en el cuadro de confirmación. Se desactiva con `no` o vacía; cualquier otro valor la deja activada, para que un error de tipeo no quite la protección. |

## Registrar el servidor en Claude Desktop

Abrí el archivo `claude_desktop_config.json`. Hay dos formas:

- desde Claude Desktop, en **Configuración → Desarrollador → Editar configuración**;
- con este comando:

```powershell
notepad "$env:APPDATA\Claude\claude_desktop_config.json"
```

Agregá el servidor dentro de `mcpServers`, reemplazando la ruta por la de tu clon. En JSON las barras invertidas van dobles:

```json
{
  "mcpServers": {
    "distribuidora": {
      "command": "uv",
      "args": ["--directory", "C:\\ruta\\a\\distribuidora-mcp", "run", "distribuidora-mcp"],
      "env": {
        "DISTRIBUIDORA_PERMITIR_ESCRITURA": "no"
      }
    }
  }
}
```

Después cerrá Claude Desktop del todo, también desde el ícono de la bandeja del sistema, y volvé a abrirlo. Algunas notas:

- **Si Claude Desktop no encuentra `uv`:** poné la ruta completa como `command`. La obtenés con `(Get-Command uv).Source`.
- **Para habilitar la escritura:** cambiá `"no"` por `"si"` y reiniciá Claude Desktop.
- **Si `%APPDATA%\Claude` está vacío:** en algunas instalaciones (por ejemplo la de Microsoft Store), el archivo está en `%LOCALAPPDATA%\Claude-Data\claude_<id>\claude_desktop_config.json`. Lo más seguro es abrirlo desde el menú **Editar configuración**. Si no, este comando lo busca:

  ```powershell
  Get-ChildItem $env:APPDATA, $env:LOCALAPPDATA -Filter claude_desktop_config.json -Recurse -Depth 3 -ErrorAction SilentlyContinue | Select-Object FullName
  ```

- **Antes de editarlo, hacé una copia:** el archivo también guarda las preferencias de la app.
- **Logs:** Claude Desktop guarda los logs de los servidores MCP (archivos `mcp*.log`) en la carpeta `logs` junto a la configuración.

## Registrar el servidor en Claude Code

Solo lectura, disponible en el proyecto actual:

```powershell
claude mcp add distribuidora -- uv --directory C:\ruta\a\distribuidora-mcp run distribuidora-mcp
```

Con escritura habilitada y disponible en todos tus proyectos (`--scope user`):

```powershell
claude mcp add distribuidora --scope user -e DISTRIBUIDORA_PERMITIR_ESCRITURA=si -- uv --directory C:\ruta\a\distribuidora-mcp run distribuidora-mcp
```

Si la ruta tiene espacios, ponela entre comillas: `--directory "C:\Mis proyectos\distribuidora-mcp"`.

Para verificar que quedó registrado, corré esto. Dentro de Claude Code, `/mcp` muestra el estado de la conexión:

```powershell
claude mcp list
```

## 8 preguntas para probarlo

1. "¿Qué productos lácteos tenemos y cuáles están por debajo del stock mínimo?"
2. "¿Cuánto aceite de girasol queda disponible, descontando lo comprometido en pedidos?"
3. "Mostrame los 10 pedidos pendientes más recientes, con cliente y total."
4. "¿Cuáles fueron los 5 productos más vendidos el mes pasado y cuánto facturaron?"
5. "Entraron 200 paquetes de polenta con el remito 4512, cargalos al stock." Esta necesita la escritura habilitada:
   - Claude primero propone el ajuste y te muestra el resumen.
   - Solo lo aplica si respondés que sí. Si tu cliente soporta elicitation, además vas a ver el cuadro de confirmación.
   - Si en modo solo lectura hacés la misma pregunta, vas a ver el rechazo.
6. "¿Qué tengo que reponer esta semana y cuánto conviene comprar de cada cosa?"
7. "Llegó el remito 4513: 200 paquetes de polenta, 50 de café molido y 100 de crema de leche. Cargalo." También necesita la escritura habilitada: se aprueba una sola vez para los tres productos.
8. "Cargué mal el último ajuste de la polenta, deshacelo." También con la escritura habilitada, después de haber cargado alguno. Si ese ajuste vino en un remito, el resumen muestra todos los productos que se van a revertir.

## Revisar la auditoría

```powershell
uv run python -c "import sqlite3; c = sqlite3.connect('datos/distribuidora.db'); [print(*f, sep=' | ') for f in c.execute('SELECT fecha, herramienta, ok, parametros FROM auditoria ORDER BY id DESC LIMIT 20')]"
```

## Estructura

```
distribuidora-mcp/
├── src/distribuidora_mcp/
│   ├── server.py         # MCPServer: registra las 9 herramientas y audita cada llamada
│   ├── consultas.py      # herramientas de lectura (conexión de solo lectura)
│   ├── cambios.py        # proponer/confirmar, tokens en memoria
│   ├── validacion.py     # reglas de todas las entradas
│   ├── auditoria.py      # tabla auditoria; oculta el token
│   ├── db.py             # conexiones de lectura y de escritura
│   ├── config.py         # variables de entorno
│   ├── datos_ejemplo.py  # generador de datos inventados
│   └── schema.sql
├── scripts/
│   ├── crear_base_ejemplo.py
│   └── generar_demo.py   # genera docs/demo-remito.gif
├── docs/demo-remito.gif
└── tests/                # pytest: cada herramienta, vencimiento del token, elicitation, modo solo lectura y stdio
```

## Notas técnicas

- **SDK:** usa el SDK oficial de MCP para Python, versión 2.3 o superior. En la versión 1 la clase del servidor se llamaba `FastMCP`; desde la 2 se llama `MCPServer` (`mcp.server.mcpserver`).
- **Transporte:** stdio. Todo el logging va a stderr, porque stdout es el canal del protocolo. Un test levanta el servidor como subproceso, igual que lo hace Claude, para comprobarlo.
- **Tokens:** viven en memoria, así que si el servidor se reinicia los tokens pendientes dejan de valer, cosa aceptable porque igual vencen en 5 minutos.
- **Elicitation:** se pide con un `Resolve(...)` del SDK, que funciona tanto con las versiones anteriores del protocolo como con la 2026-07-28. Los tests cubren las dos. En la versión nueva la confirmación va en dos rondas, así que deja dos filas en `auditoria`: una `PENDIENTE` y la del resultado.
- **Protección extra contra doble aplicación:** la columna `token_hash` de `movimientos_stock` es `UNIQUE`, así que el mismo token no puede aplicarse dos veces. En un remito, cada renglón guarda el hash del token seguido de su número (`hash:1`, `hash:2`). Una reversión guarda `deshace:` y el id del movimiento original, así que la base tampoco deja deshacer dos veces lo mismo.
- **Importes:** se guardan en centavos (`INTEGER`) y se muestran en pesos.

## Licencia

[MIT](LICENSE)
