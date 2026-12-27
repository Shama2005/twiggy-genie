# Twiggy Genie — Architecture

> Status: **Complete (Phases 1–6 implemented and verified)**. All 10 database tables, FastAPI Commerce API, Streamable HTTP MCP server (exact 8 tools), backend-enforced safety guardrails, Ollama-powered Genie AI agent, Next.js 15 App Router web app, adversarial hardening, live 25-intent evaluation harness (`scripts/run_eval.py`), and post-submission agent fixes (`0cf2565`, `116f997`, `01d37c4`) are implemented.

## 1. High-Level System Architecture

```mermaid
flowchart LR
    External["External AI Assistants<br/>(Claude, Cursor, MCP Inspector)"] -->|"Streamable HTTP /mcp<br/>Bearer JWT"| MCP["mcp_server/<br/>Twiggy MCP Server<br/>(Official Python MCP SDK)"]
    Browser["User Browser"] --> Web["frontend/<br/>Genie Web App<br/>(Next.js 15 + TS + Tailwind)"]
    Web -->|"REST + SSE<br/>Bearer JWT / HttpOnly Cookie"| API["backend/<br/>FastAPI Commerce API & Genie Agent"]
    API -->|"Streaming chat + tool calls"| Ollama["Ollama (qwen2.5:7b-instruct)"]
    API -->|"Streamable HTTP /mcp<br/>Bearer JWT"| MCP
    MCP --> SVC["Shared Commerce & Safety Services"]
    API --> SVC
    SVC -->|"SQLAlchemy 2.0 ORM"| DB[("SQLite (default local)<br/>PostgreSQL 16 (Docker/prod)")]
```

**Single source of truth:** External AI assistants and the Genie web app both hit the **exact same `/mcp` endpoint** and 8 tools (`search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`). All business rules, safety guardrails, pricing calculations, confirmation checks, and DB transactions live inside the backend service layer.

## 2. Core API Endpoints

- **Auth & Profile:** `POST /api/auth/signup`, `POST /api/auth/login`, `POST /api/auth/logout`, `POST /api/eval/token`, `GET /api/profile`, `PATCH /api/profile`
- **Catalog:** `GET /api/restaurants`, `GET /api/restaurants/{restaurant_id}`, `GET /api/restaurants/{restaurant_id}/menu`
- **Cart:** `POST /api/cart/items`, `PATCH /api/cart/items/{dish_id}`, `DELETE /api/cart/items/{dish_id}`, `DELETE /api/cart`, `POST /api/cart/preview`
- **Orders & Approval:** `POST /api/orders/preview`, `POST /api/orders/place`, `GET /api/orders`, `GET /api/orders/{order_id}`, `POST /api/orders/{order_id}/cancel`, `POST /api/orders/{order_id}/advance` (dev/eval simulator), high-value cookie-only approval routes (`GET`/`POST /api/orders/confirmations/{confirmation_ref}...`)
- **Agent:** `POST /api/agent/chat` (SSE), `GET /api/agent/conversations/{conversation_id}`, `DELETE /api/agent/conversations/{conversation_id}`
- **System:** `GET /health` (FastAPI returns `restaurants: 120, dishes: 3000`; MCP returns `/health` status)

## 3. Entity-Relationship Diagram (All 10 Tables Implemented)

All tables below are implemented in [backend/app/db/models.py](backend/app/db/models.py).

```mermaid
erDiagram
    RESTAURANTS ||--o{ DISHES : "serves (25 each)"
    USERS ||--|| PROFILES : "has"
    USERS ||--o{ CARTS : "owns"
    USERS ||--o{ ORDERS : "places"
    CARTS ||--o{ CART_ITEMS : "contains"
    DISHES ||--o{ CART_ITEMS : "referenced by"
    CARTS ||--o{ ORDER_CONFIRMATIONS : "snapshots"
    ORDERS ||--o{ ORDER_ITEMS : "contains"
    ORDERS ||--o{ ORDER_STATUS_EVENTS : "tracks lifecycle"
```

- **Catalog (`restaurants`, `dishes`):** Preserves dataset IDs (`R001`–`R120`, `D0001`–`D3000`), `CHECK` constraints (`rating`, `price_band`, `lat`, `lng`, `veg_type`, `spice_level` 0–5, positive `price`/`prep_minutes`), explicit `allergens_known` boolean for fail-closed handling, and `description_flagged` telemetry on the 8 prompt-injected descriptions.
- **Identity (`users`, `profiles`):** Portable UUID4 `String(36)` PKs, unique lowercase email index, Argon2id `password_hash`, `1:1` FK `profiles.user_id -> users.id`, `CHECK` constraints on `diet` (`veg`/`jain`/`eggetarian`/`nonveg`), `default_budget > 0`, `lat`, and `lng`.
- **Commerce & Orders (`carts`, `cart_items`, `order_confirmations`, `orders`, `order_items`, `order_status_events`):**
  - `order_items` snapshots `dish_name_snapshot` and `unit_price_snapshot` for immutable receipts.
  - `order_confirmations` binds `user_id`, `cart_id`, `cart_version`, `cart_hash`, `total_amount`, `expires_at`, and single-use consumption (`consumed_at`) plus high-value approval challenge metadata so `place_order` cannot be replayed or used after cart/profile drift.

## 4. Repository Structure

| Folder | Purpose |
| :--- | :--- |
| `backend/` | FastAPI Commerce API, Genie AI agent (`backend/app/agent/`), SQLAlchemy 2.0 ORM, Pydantic schemas, dataset ingestion (`backend/app/ingestion/`), `backend/tests/`. |
| `mcp_server/` | Remote Streamable HTTP MCP server (`/mcp`, exact 8 tools, Bearer JWT middleware). |
| `frontend/` | Next.js 15 + React 19 + TypeScript + Tailwind CSS Genie web app + Node unit tests (`frontend/tests/`). |
| `data/raw/` | Unmodified official `twiggy_genie_v1` dataset (`120` restaurants, `3,000` dishes, `40` intents). |
| `scripts/` | Reproducible live evaluation runner (`scripts/run_eval.py`). |
| `tests/` | Cross-component MCP, safety, agent, guardrail, and adversarial integration tests. |
| `docs/` | Dataset inspection report, `eval-report.md`, and `eval-results.json`. |

## 5. Key Design Decisions & Trade-offs

1. **Preserve original dataset IDs (`R001`–`R120`, `D0001`–`D3000`)** and raw untrusted descriptions (including the 8 prompt-injected listings) for authentic safety/evaluation testing.
2. **SQLAlchemy 2.0 supporting SQLite (zero-setup shared local default) and PostgreSQL 16 (Docker/production):** SQLite enables `PRAGMA foreign_keys=ON` on connect; portable `JSON` columns avoid dialect lock-in.
3. **Fail-closed safety & security boundaries:** Unknown allergens block allergic users; `<untrusted_tool_data>` XML fencing isolates tool outputs; orders >₹2,000 require separate `HttpOnly` cookie-only approval with `X-Approval-Action: confirm`; deterministic truth guards block false placement/cancellation claims; secrets (`cnf_`, `hvc_`, `cxl_`, `Bearer`, JWTs, `#challenge=`) are redacted from logs/SSE/history.
4. **Separate `mcp_server/` from `backend/`:** Clean transport boundary with zero duplicated business logic; both share the same `JWT_SECRET_KEY` and database.
5. **Agent reliability & local CPU performance trade-offs:**
   - Single-worker in-memory `ConversationStore` (zero Redis dependency; resets on restart).
   - Strict schema validation + bounded 1-retry read-only argument recovery (`0cf2565`); mutating tools never auto-retry.
   - Compact top-6 `search_restaurants` LLM projection (`116f997`), cutting payload size by ~85% to prevent 4,096-token context eviction on local CPU Ollama while keeping REST/MCP/SSE payloads full.
   - Per-turn server-verified profile context injection (`city`, `diet`, `allergens`, `default_budget`) with placeholder-city normalization/rejection (`01d37c4`).
