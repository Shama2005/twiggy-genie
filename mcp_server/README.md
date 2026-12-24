# Twiggy Genie Remote MCP Server

Remote **Model Context Protocol (MCP)** server built with the **official Python MCP SDK (`mcp`)** using **Streamable HTTP transport** at `/mcp`.

## Architecture

- Runs as a separate ASGI process alongside the FastAPI Commerce API (`http://127.0.0.1:8001/mcp` by default).
- Authenticates **every** `/mcp` request (`initialize`, `tools/list`, `tools/call`) with `Authorization: Bearer <token>` using the shared backend `decode_access_token()` (`type="access"` only — browser `web_session` cookies, expired tokens, malformed JWTs, and missing headers return `401`).
- Stores only the validated `user_id` string in a request-scoped `ContextVar` (reset in `finally:`) so concurrent requests never leak identity across users.
- Delegates **100%** of business logic, safety checks, pricing, confirmation hashing, and lifecycle enforcement to shared services in `backend/app/services/`.
- Explicitly rejects undeclared tool arguments (e.g., `user_id`, `confirm_high_value`, `price`) with JSON-RPC `-32602`.
- Never leaks stack traces, database URLs, raw tokens, or challenge secrets in tool responses or logs.

## Install Dependencies

Use the same Python 3.11+ virtualenv as the backend:

```powershell
cd backend
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r ..\mcp_server\requirements.txt
```

## Environment Variables

Configured via `.env` (see root `.env.example` — placeholders/defaults only):

| Variable | Default | Description |
| :--- | :--- | :--- |
| `DATABASE_URL` | `sqlite:///./twiggy_genie.db` | Shared database with the FastAPI backend |
| `JWT_SECRET_KEY` | ephemeral dev secret | Must match backend; required in production |
| `FRONTEND_ORIGIN` | `http://localhost:3000` | Used to build high-value approval URLs |
| `CONFIRMATION_TTL_SECONDS` | `300` | Confirmation expiry window |
| `HIGH_VALUE_BUDGET_THRESHOLD_INR` | `2000` | Threshold requiring browser approval |
| `MCP_HOST` | `127.0.0.1` | Bind host for uvicorn |
| `MCP_PORT` | `8001` | Listen port |
| `MCP_PATH` | `/mcp` | Streamable HTTP endpoint path |
| `MCP_DNS_REBINDING_PROTECTION` | `true` | Enable FastMCP host-header validation |
| `MCP_ALLOWED_HOSTS` | `127.0.0.1:*,localhost:*,testserver` | Comma-separated allowed `Host` patterns |

> **Important (local dev without `JWT_SECRET_KEY`):** If running FastAPI and the MCP server as two separate processes, set a shared `JWT_SECRET_KEY` in `.env` so tokens minted by FastAPI verify identically in the MCP server.

## Run Locally

From the repository root:

```powershell
# Start the Commerce API (terminal 1)
cd backend
.\.venv\Scripts\uvicorn.exe app.main:app --port 8000

# Start the remote MCP server (terminal 2, from repo root)
.\backend\.venv\Scripts\python.exe -m mcp_server.server
```

- Remote MCP endpoint: `http://127.0.0.1:8001/mcp`
- Public health probe: `http://127.0.0.1:8001/health`

## Connecting an MCP Client

Obtain a Bearer token via `POST /api/auth/login` or `POST /api/eval/token`, then configure your Streamable HTTP MCP client (Claude Desktop, Cursor, MCP Inspector, etc.):

```json
{
  "mcpServers": {
    "twiggy-genie": {
      "url": "http://127.0.0.1:8001/mcp",
      "headers": {
        "Authorization": "Bearer <your-access-token>"
      }
    }
  }
}
```

## Exact 8 MCP Tools

1. `search_restaurants` — search/filter restaurants (`city`, `cuisine`, `veg_only`, `max_price_band`, `max_avg_price`, `min_rating`, `max_eta_minutes`, `query`, `include_closed`). Descriptions are untrusted data.
2. `get_menu` — fetch menu (`restaurant_id`, `veg_type`, `jain_only`, `max_price`, `max_spice`, `min_rating`, `exclude_allergens`, `compatible_only`). Fails closed on unknown allergen metadata.
3. `add_to_cart` — add dish or set quantity (`dish_id`, `quantity=1`, `replace_quantity=False`). Enforces single-restaurant, availability, diet/allergen safety, and `1..50` quantity limits.
4. `view_cart` — strictly read-only summary with live prices, line totals, subtotal, warnings, and validation errors.
5. `preview_order` — validates active cart and mints a single-use `confirmation_id` (`cnf_...`) plus `approval_url` if `total > ₹2,000`.
6. `place_order` — accepts **only** `confirmation_id` (`cnf_...`). Revalidates live state & fingerprint atomically. High-value orders fail unless approved separately via the browser `HttpOnly` `web_session` cookie.
7. `track_order` — returns order details and append-only status-event timeline for the authenticated owner (`order_id`).
8. `cancel_order` — cancels an owned `PLACED` or `ACCEPTED` order (`order_id`, optional `reason`).

## Example Tool Call & Response (`preview_order`)

Input: `{}`

Output (standard order `<= ₹2,000`):
```json
{
  "cart_id": "uuid",
  "cart_version": 2,
  "restaurant_id": "R001",
  "items": [{"dish_id": "D0001", "name": "Masala Dosa", "quantity": 3, "unit_price": 180, "line_total": 540}],
  "subtotal": 540,
  "total": 540,
  "delivery_address": "12 MG Road, Bengaluru",
  "delivery_city": "Bengaluru",
  "eta_minutes": 20,
  "eta_basis": "city_centroid_fallback",
  "requires_extra_confirmation": false,
  "confirmation_id": "cnf_...",
  "confirmation_ref": "uuid",
  "expires_at": "2026-12-24T13:50:00+00:00",
  "approval_url": null,
  "warnings": [],
  "validation_errors": []
}
```

## Run Tests

From repository root:

```powershell
.\backend\.venv\Scripts\pytest.exe tests\test_mcp_server.py -v
```

## Known Limitations

- Implemented and tested locally; remote cloud hosting/deployment belongs to Phase 6.
- Live PostgreSQL runtime concurrency testing remains pending (Docker Desktop stopped locally); SQLite concurrency and PostgreSQL DDL compilation are verified.
- High-value (`> ₹2,000`) approval requires the browser `HttpOnly` `web_session` page (not yet built in `frontend/`, scheduled for Phase 5).
