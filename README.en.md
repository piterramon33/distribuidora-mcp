# distribuidora-mcp

[![tests](https://github.com/piterramon33/distribuidora-mcp/actions/workflows/tests.yml/badge.svg)](https://github.com/piterramon33/distribuidora-mcp/actions/workflows/tests.yml)

[Español](README.md) · **English**

An [MCP](https://modelcontextprotocol.io) server for a **fictional food distributor** (*distribuidora*). It lets Claude (Claude Desktop and Claude Code) answer natural-language questions about stock, orders and sales, and adjust stock **only through a two-step confirmation** and only when writes are enabled.

> All data is made up: generic unbranded products, imaginary shops, and randomly generated orders from a fixed seed. Tool names, parameters and messages are in Spanish because the fictional business is Argentine.

![Three-screen demo: a delivery note with three products is proposed, the server asks for confirmation showing a summary of the changes and, once approved, stock is updated](docs/demo-remito.gif)

*A real run of the server on the sample data, driven by a test client ([`scripts/generar_demo.py`](scripts/generar_demo.py)) that also sends the approval; on-screen text is in Spanish. The three screens are propose, confirm and result. In Claude, the model picks the tools, the app draws the dialog and the person answers it.*

## Tools

| Tool | Kind | What it does |
|---|---|---|
| `buscar_producto(texto)` | read | Search by name, SKU or category, ignoring accents and case. At most 20 results. |
| `stock_producto(sku)` | read | Current stock, minimum stock, units committed to orders that have not shipped yet, and what is available. |
| `productos_a_reponer(limite)` | read | What to buy: products whose available units (stock minus what is committed) fall short of the minimum, most urgent first, with a suggested quantity. `limite` between 1 and 100, default 20. |
| `pedidos_por_estado(estado, limite)` | read | Orders in a given status, newest first. `limite` between 1 and 100, default 20. |
| `ventas_por_periodo(desde, hasta)` | read | Sales grouped by product between two dates (366 days max). |
| `proponer_ajuste_stock(sku, cantidad, motivo)` | write, step 1 | Computes the change and returns a summary plus a token valid for 5 minutes. **Does not change stock or orders**: the only thing it writes is its audit row. |
| `proponer_remito(numero, renglones)` | write, step 1 | The same for a delivery note (*remito*) with several products: 1 to 20 lines, each with `sku` and `cantidad`, and a single token for all of them. Warns if that number was already recorded with this tool; it does not detect one entered as a single adjustment with a different reason. |
| `proponer_deshacer(movimiento_id)` | write, step 1 | The same for reverting an adjustment entered by mistake (*deshacer* means undo). If it came in a delivery note, the whole note is reverted. |
| `confirmar_cambio(token)` | write, step 2 | Applies the proposed change (adjustment, delivery note or reversal) and records it. If the client supports it, the user sees a confirmation dialog first. Each token works once. |

Order statuses are `pendiente` (pending), `confirmado` (confirmed), `en_preparacion` (being prepared), `enviado` (shipped), `entregado` (delivered) and `cancelado` (cancelled). Sales count every status except `pendiente` and `cancelado`.

The quantity suggested by `productos_a_reponer` brings available units up to twice the minimum stock. It is a simple rule: it ignores how fast a product sells and any purchases already on the way.

`cantidad` is a delta: `+200` records incoming goods and `-15` records a write-off. Zero is rejected, and so is any adjustment that would take stock below zero. On a delivery note, quantities are always positive and a product cannot appear twice.

Undoing deletes nothing: it adds the opposite movement, starting from the stock at that moment. Each movement can be undone once, a reversal cannot itself be undone, and the request is refused if any stock would go negative. `confirmar_cambio` returns the `movimiento_id`, and `stock_producto` shows the one for each product's latest adjustment. There is no tool that lists earlier movements.

## Security

- **Read-only by default.** Writes are enabled only with `DISTRIBUIDORA_PERMITIR_ESCRITURA=si`, exactly that. Any other value, or the variable unset, keeps the server read-only, and all four write tools refuse the call with a message explaining how to enable them.
- **Two-step confirmation.**
  - `proponer_ajuste_stock`, `proponer_remito` and `proponer_deshacer` touch no business table: the proposal lives in memory, and the token is stored only as a SHA-256 hash. The only thing they leave in the database is their audit row.
  - If the client supports [elicitation](https://modelcontextprotocol.io/specification/2025-11-25/client/elicitation), `confirmar_cambio` asks the user for approval in a dialog that shows the summary. If the person declines, cancels or leaves the box unticked, nothing is applied and the token is voided.
  - With `DISTRIBUIDORA_EXIGIR_CUADRO=si`, that dialog is mandatory: if the client cannot show it, `confirmar_cambio` refuses the change. It is off by default, because with it on, stock cannot be changed from a client without elicitation.
  - **Before turning it on, check that your client shows the dialog.** In tests with Claude Code it appeared once, but not in five later confirmations, made in sessions that had been interrupted and resumed; the cause was not determined. To find out, confirm a test adjustment and look at the `aprobacion` field in the result: `cuadro_de_confirmacion` (dialog) or `solo_token` (token only).
  - Each token is good for one attempt: applied, declined, expired or conflicting, it never works again.
  - If stock changed since the proposal, nothing is applied and you must propose again.
  - The stock update and the `movimientos_stock` row are written in the same transaction.
  - A delivery note is applied in full or not at all: if one line fails, none is recorded. The same goes for undoing it.
- **Every call is audited.** The `auditoria` table stores the tool, parameters, result, success flag and UTC timestamp. That includes failed calls: validation errors, read-only refusals, expired tokens, arguments of the wrong type and unknown tools. The token is never stored, neither in the parameters nor in the result. For applied changes, the `aprobacion` field in the result says whether the person approved in the dialog (`cuadro_de_confirmacion`) or the client does not support it and the token was enough (`solo_token`).
- **No free-form SQL.** Every query is fixed and parameterised, with a `LIMIT`. Read tools use an SQLite connection opened in `ro` mode with `PRAGMA query_only`, so they cannot write even by mistake.
- **Input validation:** real `YYYY-MM-DD` dates, ordered periods, allowed statuses, SKU format, non-zero integer quantities, limits between 1 and 100, and `%` and `_` escaped in searches.

**An honest limit:** an MCP server cannot prove that a human approved a change. The token guarantees that what gets confirmed is exactly what was proposed, and that it expires after 5 minutes. The confirmation dialog takes the model out of the loop, but the client is what shows and answers it: one that answers on its own would bypass it, even when the dialog is mandatory. If the client does not support elicitation and the dialog is not mandatory, human approval depends on three other things:

- the client, since Claude Desktop and Claude Code ask for permission before running each tool;
- the tool description, which tells the model to ask the user;
- the `destructiveHint` annotation on `confirmar_cambio`.

Do not grant "Allow always" on `confirmar_cambio` if you want to keep that control.

## Installation (Windows, PowerShell)

Requirements: Python 3.11 or newer and [uv](https://docs.astral.sh/uv/), which is recommended.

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

The script creates `datos\distribuidora.db` with 60 products, 15 customers and 300 orders over the last 180 days. It accepts these options:

- `--forzar`: rebuild the database if it already exists.
- `--hasta 2026-06-30`: pin the date of the last order.
- `--ruta`: write it somewhere else.

<details>
<summary>Without uv, using pip</summary>

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e . pytest
python scripts\crear_base_ejemplo.py
pytest
```

In the client configuration, use `C:\\path\\to\\distribuidora-mcp\\.venv\\Scripts\\python.exe` as `command` and `["-m", "distribuidora_mcp"]` as `args`.
</details>

### Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `DISTRIBUIDORA_DB` | `datos\distribuidora.db` inside the repo | Path to the SQLite database. |
| `DISTRIBUIDORA_PERMITIR_ESCRITURA` | unset, meaning read-only | The exact value `si` enables stock adjustments. |
| `DISTRIBUIDORA_EXIGIR_CUADRO` | unset, meaning optional | With `si`, only changes approved in the confirmation dialog are applied. `no` or empty turns it off; any other value leaves it on, so a typo cannot remove the protection. |

## Register the server in Claude Desktop

Open `claude_desktop_config.json`. There are two ways:

- from Claude Desktop, under **Settings → Developer → Edit Config**;
- with this command:

```powershell
notepad "$env:APPDATA\Claude\claude_desktop_config.json"
```

Add the server under `mcpServers`, replacing the path with your clone's. Backslashes must be doubled in JSON:

```json
{
  "mcpServers": {
    "distribuidora": {
      "command": "uv",
      "args": ["--directory", "C:\\path\\to\\distribuidora-mcp", "run", "distribuidora-mcp"],
      "env": {
        "DISTRIBUIDORA_PERMITIR_ESCRITURA": "no"
      }
    }
  }
}
```

Then quit Claude Desktop completely, including from the system tray icon, and open it again. A few notes:

- **If Claude Desktop cannot find `uv`:** use the full path as `command`. You can get it with `(Get-Command uv).Source`.
- **To enable writes:** change `"no"` to `"si"` and restart Claude Desktop.
- **If `%APPDATA%\Claude` is empty:** on some installs (the Microsoft Store one, for example), the file lives at `%LOCALAPPDATA%\Claude-Data\claude_<id>\claude_desktop_config.json`. The safest route is the **Edit Config** menu. Otherwise, this command finds it:

  ```powershell
  Get-ChildItem $env:APPDATA, $env:LOCALAPPDATA -Filter claude_desktop_config.json -Recurse -Depth 3 -ErrorAction SilentlyContinue | Select-Object FullName
  ```

- **Make a copy before editing it:** the file also stores the app's preferences.
- **Logs:** Claude Desktop keeps MCP server logs (`mcp*.log` files) in the `logs` folder next to the config.

## Register the server in Claude Code

Read-only, available in the current project:

```powershell
claude mcp add distribuidora -- uv --directory C:\path\to\distribuidora-mcp run distribuidora-mcp
```

With writes enabled and available in all your projects (`--scope user`):

```powershell
claude mcp add distribuidora --scope user -e DISTRIBUIDORA_PERMITIR_ESCRITURA=si -- uv --directory C:\path\to\distribuidora-mcp run distribuidora-mcp
```

If the path contains spaces, quote it: `--directory "C:\My projects\distribuidora-mcp"`.

To check that it is registered, run this. Inside Claude Code, `/mcp` shows the connection status:

```powershell
claude mcp list
```

## 8 questions to try

The server works in any language. These are the Spanish prompts with a translation:

1. "¿Qué productos lácteos tenemos y cuáles están por debajo del stock mínimo?" (Which dairy products do we carry, and which are below minimum stock?)
2. "¿Cuánto aceite de girasol queda disponible, descontando lo comprometido en pedidos?" (How much sunflower oil is available after subtracting what is committed to orders?)
3. "Mostrame los 10 pedidos pendientes más recientes, con cliente y total." (Show the 10 most recent pending orders with customer and total.)
4. "¿Cuáles fueron los 5 productos más vendidos el mes pasado y cuánto facturaron?" (What were last month's 5 best-selling products and how much revenue did they bring in?)
5. "Entraron 200 paquetes de polenta con el remito 4512, cargalos al stock." (200 packs of polenta arrived on delivery note 4512, add them to stock.) This one needs writes enabled:
   - Claude first proposes the adjustment and shows you the summary.
   - It applies it only if you say yes. If your client supports elicitation, you also see the confirmation dialog.
   - Asking the same thing in read-only mode shows the refusal.
6. "¿Qué tengo que reponer esta semana y cuánto conviene comprar de cada cosa?" (What do I need to restock this week, and how much of each should I buy?)
7. "Llegó el remito 4513: 200 paquetes de polenta, 50 de café molido y 100 de crema de leche. Cargalo." (Delivery note 4513 arrived: 200 packs of polenta, 50 of ground coffee and 100 of cream. Add it to stock.) This one also needs writes enabled: a single approval covers all three products.
8. "Cargué mal el último ajuste de la polenta, deshacelo." (I got the last polenta adjustment wrong, undo it.) Also with writes enabled, and once there is an adjustment to undo. If it came in a delivery note, the summary shows every product that will be reverted.

## Inspect the audit log

```powershell
uv run python -c "import sqlite3; c = sqlite3.connect('datos/distribuidora.db'); [print(*f, sep=' | ') for f in c.execute('SELECT fecha, herramienta, ok, parametros FROM auditoria ORDER BY id DESC LIMIT 20')]"
```

## Layout

```
distribuidora-mcp/
├── src/distribuidora_mcp/
│   ├── server.py         # MCPServer: registers the 9 tools and audits every call
│   ├── consultas.py      # read tools (read-only connection)
│   ├── cambios.py        # propose/confirm, in-memory tokens
│   ├── validacion.py     # rules for every input
│   ├── auditoria.py      # audit table; hides the token
│   ├── db.py             # read and write connections
│   ├── config.py         # environment variables
│   ├── datos_ejemplo.py  # fake data generator
│   └── schema.sql
├── scripts/
│   ├── crear_base_ejemplo.py
│   └── generar_demo.py   # generates docs/demo-remito.gif
├── docs/demo-remito.gif
└── tests/                # pytest: every tool, token expiry, elicitation, read-only mode and stdio
```

## Technical notes

- **SDK:** built on the official MCP Python SDK, version 2.3 or newer. In version 1 the server class was called `FastMCP`; since version 2 it is `MCPServer` (`mcp.server.mcpserver`).
- **Transport:** stdio. All logging goes to stderr, because stdout carries the protocol. A test launches the server as a subprocess, the same way Claude does, to check this.
- **Tokens:** they live in memory, so pending tokens stop working if the server restarts. That is acceptable, since they expire after 5 minutes anyway.
- **Elicitation:** requested through the SDK's `Resolve(...)`, which works with both earlier protocol versions and 2026-07-28. The tests cover both. In the newer version the confirmation takes two rounds, so it leaves two rows in `auditoria`: one `PENDIENTE` (pending) and the outcome.
- **Extra guard against double application:** the `token_hash` column of `movimientos_stock` is `UNIQUE`, so the same token can never be applied twice. On a delivery note, each line stores the token hash followed by its number (`hash:1`, `hash:2`). A reversal stores `deshace:` plus the id of the original movement, so the database also refuses to undo the same thing twice.
- **Amounts:** stored in cents (`INTEGER`) and shown in Argentine pesos.

## License

[MIT](LICENSE)
