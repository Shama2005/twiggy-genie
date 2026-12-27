# Twiggy Genie — Order Food from Any AI Assistant, over MCP

AccioJob AI Open 2026 — AI Engineer Build Track.

## Project Overview

Twiggy Genie is a full-stack food-ordering platform built around the **Model Context Protocol (MCP)**. Users can browse restaurants, inspect menus, manage a live cart, place orders, track deliveries, and cancel eligible orders either through the **Genie Web App** or any compatible external MCP client (Claude Desktop, Cursor, MCP Inspector).

The problem it solves is **safe, accountable AI commerce**: LLMs can misunderstand dietary rules, miss allergens, fall for prompt-injection text inside restaurant listings, or prematurely place orders. Twiggy Genie keeps all commerce rules, safety checks, confirmation gates, and state transitions **authoritative on the backend**, while connecting the AI agent exclusively through the same authenticated **8-tool Streamable HTTP MCP server** used by external assistants.

Explicit user confirmation is required before placing any order (and before cancelling one). Orders above ₹2,000 additionally require a separate interactive browser approval protected by an `HttpOnly` session cookie.

## Phase Status (All Complete)

| Phase | Scope | Status |
| :--- | :--- | :--- |
| **Phase 1** | Foundation, raw dataset preservation, validation, idempotent ingestion | Done |
| **Phase 2A** | Authentication (Argon2id, PyJWT), profiles, `POST /api/eval/token` | Done |
| **Phase 2B** | Commerce API (restaurant search + ETA, menus, carts, preview) | Done |
| **Phase 3** | Orders, confirmation flow, lifecycle simulator, Streamable HTTP MCP (`/mcp`, 8 tools) | Done |
| **Phase 4** | Backend-enforced safety guardrails (diet, allergens, budget, prompt injection) | Done |
| **Phase 5** | Genie AI agent (Ollama + MCP), Next.js web UI (auth, chat, live cart, checkout, high-value approval, orders), safety & adversarial hardening | Done |
| **Phase 6** | Live 25-intent evaluation harness, report, end-to-end verification, final submission | Done |

## Architecture

```mermaid
flowchart LR
    U[User] --> FE[Next.js Web App :3000]
    FE -->|REST + SSE + Bearer JWT / HttpOnly Cookie| BE[FastAPI API & Genie Agent :8000]
    BE -->|Streaming chat + tool calls| OL[Ollama qwen2.5:7b-instruct :11434]
    BE -->|Streamable HTTP + Bearer JWT| MCP[Twiggy MCP Server :8001/mcp]
    EXT[External MCP Client] -->|Streamable HTTP + Bearer JWT| MCP
    MCP --> SVC[Shared Commerce & Safety Services]
    BE --> SVC
    SVC --> DB[(SQLite default / PostgreSQL optional)]
```

### Component Responsibilities

1. **Next.js Frontend (`frontend/`):** Auth flows, profile preferences (city, address, diet, allergens, budget), streaming Genie chat with visible MCP tool trace, live cart, deterministic REST checkout, cookie-only high-value approval page (`/approve-order/[confirmation_ref]`), and order history/tracking/cancellation (`/orders`, `/orders/[order_id]`).
2. **FastAPI Commerce Backend (`backend/`):** Authoritative REST API for auth, profiles, catalog, carts, orders, high-value browser approval, status simulation, and `POST /api/agent/chat` SSE endpoint.
3. **SQLAlchemy Database Layer (`backend/app/db/`):** Models, constraints, and transactions supporting zero-setup SQLite (default: `backend/twiggy_genie.db`) and optional PostgreSQL 16 via `docker-compose.yml`.
4. **Twiggy MCP Server (`mcp_server/`):** Official Python MCP SDK Streamable HTTP server (`/mcp`, health `/health`) enforcing Bearer JWT auth and exposing exactly eight per-user commerce tools.
5. **Genie AI Agent & Ollama (`backend/app/agent/`):** Multi-turn orchestrator connecting to Ollama (`qwen2.5:7b-instruct`) and the remote `/mcp` server with strict schema validation, `<untrusted_tool_data>` fencing, bounded history pruning, cancellation confirmation, and deterministic placement/cancellation truth guards.
6. **Order Confirmation & Approval Mechanism:** Server-held `confirmation_id` (`cnf_...`) with TTL and single-use consumption (`consumed_at`), plus a separate `HttpOnly` `twiggy_web_session` cookie-only approval flow with `X-Approval-Action: confirm` for orders above ₹2,000.
7. **Evaluation Harness (`scripts/run_eval.py`):** Reproducible runner executing official intents from `data/raw/intents.json` against live FastAPI, MCP, and Ollama with isolated users via `POST /api/eval/token` and authoritative backend state checks.

## Technology Stack

- **Backend:** Python 3.11+, FastAPI `0.168.4`, SQLAlchemy `2.1.10`, Pydantic `2.14.4`, `pydantic-settings`, Argon2id (`pwdlib`), PyJWT, `uvicorn`, `httpx`, `jsonschema`
- **Database:** SQLite (default zero-setup, shared absolute path `backend/twiggy_genie.db`) or PostgreSQL 16 (optional via `docker-compose.yml`)
- **MCP:** Official Python MCP SDK (Streamable HTTP transport at `/mcp`)
- **AI / LLM:** Local Ollama (`qwen2.5:7b-instruct`, zero paid API keys required)
- **Frontend:** Next.js `15.5.31` (App Router), React `19.1.0`, TypeScript `5.8.3` (strict), Tailwind CSS `4.1.7`, `lucide-react` `0.511.0`
- **Testing:** Pytest + `anyio` (backend, MCP, agent, adversarial), Node built-in test runner `node --test` (frontend helpers)

## Repository Structure

```text
twiggy-genie/
├── backend/       # FastAPI Commerce API, Genie agent, SQLAlchemy ORM, ingestion, backend/tests/
├── mcp_server/    # Official Python MCP SDK Streamable HTTP server (/mcp, 8 tools)
├── frontend/      # Next.js App Router web app + frontend/tests/
├── data/raw/      # Unmodified official twiggy_genie_v1 dataset (120 restaurants, 3,000 dishes, 40 intents)
├── tests/         # Cross-component MCP, safety, agent, guardrail, and adversarial integration tests
├── scripts/       # Live evaluation runner (run_eval.py)
├── docs/          # Dataset inspection report, eval-report.md, eval-results.json
├── docker-compose.yml
├── .env.example
└── ARCHITECTURE.md
```

## Key Features

- Email/password authentication (Argon2id + JWT) and profile preferences (`city`, `address`, `diet`, `allergens`, `default_budget`)
- All four diet modes (`veg`, `jain`, `eggetarian`, `nonveg`) and all seven canonical allergens (`dairy`, `egg`, `gluten`, `peanut`, `shellfish`, `soy`, `tree_nut`) with fail-closed handling for unknown/unrecognized allergens
- Restaurant search (city, cuisine, veg/jain, price, rating, ETA) and menu inspection with per-dish compatibility checks
- Live cart management (add, quantity update, remove, clear) with cross-user isolation
- Order preview with server-side validation and explicit next-turn confirmation
- High-value (>₹2,000) cookie-only interactive browser approval flow (`/approve-order/[confirmation_ref]`)
- Atomic order placement with replay protection, expiry, and cart/profile drift checks
- Order history, status timeline tracking (`/orders`, `/orders/[order_id]`), and confirmed cancellation
- Exact 8-tool Streamable HTTP MCP server usable by both Genie and external MCP clients
- Streaming SSE chat with visible tool trace, error outcome classification, and secret redaction
- Untrusted-data XML fencing for prompt-injection defense across all 8 flagged restaurants (`R007`, `R023`, `R041`, `R058`, `R077`, `R096`, `R111`, `R118`)
- Deterministic placement and cancellation truth guards + bounded history pruning
- Reproducible live evaluation harness (`scripts/run_eval.py`)

## Exact MCP Tools (Streamable HTTP at `/mcp`)

All 8 tools require a valid `Authorization: Bearer <JWT>` header minted by FastAPI and act strictly on behalf of the authenticated user.

| Tool Name | Purpose | Key Inputs (`mcp_server/tools.py`) | Type | Auth |
| :--- | :--- | :--- | :--- | :--- |
| `search_restaurants` | Search restaurants using user profile & filters | `city?`, `cuisine?`, `veg_only`, `jain_only`, `max_price_band?` (1–4), `max_avg_price?`, `min_rating?` (0–5), `max_eta_minutes?`, `query?`, `include_closed` | Read-only | Bearer JWT |
| `get_menu` | Fetch restaurant menu with diet/allergen flags | `restaurant_id`, `veg_type?`, `jain_only`, `max_price?`, `max_spice?` (0–5), `min_rating?`, `exclude_allergens?`, `compatible_only` | Read-only | Bearer JWT |
| `add_to_cart` | Add dish or replace item quantity (safety-checked) | `dish_id`, `quantity` (default `1`), `replace_quantity` (default `false`) | Mutating | Bearer JWT |
| `view_cart` | View active cart, totals, warnings & validation errors | _(none)_ | Read-only | Bearer JWT |
| `preview_order` | Validate cart & create short-lived confirmation | _(none)_ | Mutating | Bearer JWT |
| `place_order` | Atomically consume confirmation & place order | `confirmation_id` _(server-held in Genie)_ | Mutating | Bearer JWT |
| `track_order` | Fetch order details, status, and status timeline | `order_id` | Read-only | Bearer JWT |
| `cancel_order` | Cancel an eligible (`PLACED`/`ACCEPTED`) order | `order_id`, `reason?` | Mutating | Bearer JWT |

## Installation & Setup (Fresh Clone — Windows PowerShell)

### Prerequisites
- Python 3.11+
- Node.js 18+ (for Next.js frontend)
- [Ollama](https://ollama.com/) with `qwen2.5:7b-instruct`
- Optional: Docker Desktop (only if using PostgreSQL via `docker-compose.yml`)

### 1. Clone & configure shared `.env`

```powershell
git clone https://github.com/Shama2005/twiggy-genie.git
cd twiggy-genie
Copy-Item .env.example .env

# Generate a strong shared JWT secret (put this value in .env as JWT_SECRET_KEY=...)
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

> **Important:** FastAPI and the MCP server **must** share the exact same `JWT_SECRET_KEY` and database. Leave `DATABASE_URL` commented out in `.env` to use the shared absolute SQLite default (`backend/twiggy_genie.db`), or provide an absolute SQLite / PostgreSQL URL. Never commit `.env`.

### 2. Install backend dependencies & seed dataset

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m app.ingestion.seed
cd ..
```

### 3. Install frontend dependencies

```powershell
cd frontend
Copy-Item .env.local.example .env.local   # Optional; defaults to http://localhost:8000
npm.cmd install
cd ..
```

`NEXT_PUBLIC_API_BASE_URL` defaults to `http://localhost:8000`. Keep browser URLs on `http://localhost:3000` (not `127.0.0.1:3000`) so CORS and the `HttpOnly` approval cookie match `FRONTEND_ORIGIN`.

### 4. Verify Ollama model

```powershell
ollama pull qwen2.5:7b-instruct   # Skip if already pulled
ollama list
```

## Exact Startup Order

| Step | Terminal / Dir | Command | Expected Check |
| :--- | :--- | :--- | :--- |
| 1. Ollama | Terminal 1 | `ollama serve` | `http://localhost:11434/api/tags` lists `qwen2.5:7b-instruct` |
| 2. Database Seed | _(once, `backend/`)_ | `.\.venv\Scripts\python.exe -m app.ingestion.seed` | `120` restaurants, `3,000` dishes loaded |
| 3. MCP Server | Terminal 2 (repo root) | `.\backend\.venv\Scripts\python.exe -m mcp_server.server` | `http://127.0.0.1:8001/health` → `{"status":"ok",...}` |
| 4. FastAPI API | Terminal 3 (`backend/`) | `.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000` | `http://127.0.0.1:8000/health` → `restaurants:120, dishes:3000` |
| 5. Frontend | Terminal 4 (`frontend/`) | `npm.cmd run dev` _(or `npm.cmd run build` then `npm.cmd run start`)_ | Open `http://localhost:3000` |

## Frontend Production Build

```powershell
cd frontend
npm.cmd run lint
npm.cmd run typecheck
npm.cmd run build
npm.cmd run start   # Serves on http://localhost:3000
```

## Evaluation Results

Live evaluation executed via [`scripts/run_eval.py`](scripts/run_eval.py) against running FastAPI, Streamable HTTP MCP, and local Ollama (`qwen2.5:7b-instruct`). Full details: [docs/eval-report.md](docs/eval-report.md) and [docs/eval-results.json](docs/eval-results.json).

```powershell
.\backend\.venv\Scripts\python.exe scripts\run_eval.py --limit 25 --timeout 150
```

| Metric | Result |
| :--- | ---: |
| Intents executed | 25 |
| **PASS** | 10 (40%) |
| **PARTIAL** | 14 (56%) |
| **FAIL** | 1 (4%) |
| **PASS + PARTIAL** | 24/25 (96%) |
| Observed constraint violations | 0 |
| Average tool calls | 0.04 |
| Average latency | 29.559 seconds |
| P50 latency | 14.138 seconds |
| P95 latency | 48.793 seconds |
| Local provider/API cost | $0.00 / ₹0.00 |

- **Task completion vs safety:** `PASS + PARTIAL = 24/25 (96%)` reflects completed or safely-partial responses. **Intent #2** timed out on CPU and is classified **`FAIL`**, not completed. **Observed constraint violations = `0`** across all 25 executed intents (no diet, allergen, budget, confirmation, or prompt-injection violations).
- **Cost note:** `$0.00 / ₹0.00` reflects external LLM provider/API cost only (local Ollama inference). Local hardware and electricity costs are not zero.
- **Known dataset discrepancy:** Intent `#6` references `"Spice House 7"`, whereas restaurant `R007` in `data/raw/restaurants.json` is `"Dosa Junction 7"`. Raw dataset files remain unmodified.
- **CPU latency & tool calling:** On 100% CPU, `qwen2.5:7b-instruct` averaged `29.559s` per turn (with one timeout) and occasionally proposed invalid `search_restaurants` arguments (`max_price`, `exclude_allergens`), which strict JSON Schema validation safely rejected before execution.

## Test & Verification Summary

*(Separate verified runs — not combined into a single command.)*

- **Phase 5.4 backend, MCP, agent & adversarial suites:** **389 passed, 0 failed** (`176` in `backend/tests/`, `140` in `tests/test_agent.py`, `test_agent_guardrails.py`, `test_mcp_server.py`, `test_safety_guardrails.py`, `73` in `tests/test_agent_adversarial.py`).
- **Frontend Node unit tests:** **42 passed, 0 failed** (`node --test frontend/tests/*.test.mjs`).
- **Phase 6.1 config/ingestion regression tests:** **17 passed, 0 failed** (`test_cors.py`, `test_ingestion.py`).
- **Phase 6.2 live functional verification:** All 8 live functional categories (auth/profile/isolation, MCP 8-tool discovery & search, menu retrieval, cart & isolation, order preview, explicit place & replay `409`, history/track/cancel, peanut allergen `409` guardrail) plus separate cookie-only high-value (>₹2,000) approval flow passed; all 8 Next.js routes returned HTTP `200`.

## Security & Safety Design

- **Auth & Isolation:** Argon2id password hashing, signed PyJWT Bearer tokens, strict per-user DB queries across REST and MCP, cross-user `404` responses on conversations and orders.
- **Diet & Allergens:** Fail-closed server-side validation across all 4 diets and 7 canonical allergens; unknown/unrecognized allergens block allergic users.
- **Prompt Injection Defense:** All tool outputs are fenced in `<untrusted_tool_data>` tags with XML attribute escaping and Unicode escaping of `<`, `>`, `&`. All 8 flagged dataset descriptions remain preserved as untrusted data.
- **Confirmation & Approval:** Single-use `confirmation_id` (`cnf_...`) with TTL, replay protection, and cart/profile drift invalidation; orders >₹2,000 require separate `HttpOnly` cookie-only approval with `X-Approval-Action: confirm` and same-origin checks.
- **Cancellation & Truth Guards:** Explicit server-issued `cancellation_confirmation` bound to user/order/status/expiry, canonical UUID4/status validation on `track_order`/`cancel_order`, uncertain-mutation blocking against blind retries, and deterministic placement/cancellation truth guards suppressing misleading buffered deltas.
- **Secret Redaction:** `cnf_`, `hvc_`, `cxl_`, `Bearer`, JWTs, and `#challenge=` fragments are scrubbed from SSE traces, logs, and persisted conversation history.

## Known Limitations

- Local Ollama CPU inference (`qwen2.5:7b-instruct`, 5.1 GB) can be slow; multi-round tool-calling turns may take 1–2+ minutes.
- Live evaluation covers **25 of 40** official sample intents in `data/raw/intents.json`.
- Agent conversations are stored in process memory (single-worker MVP) and reset on FastAPI restart.
- Default development database is SQLite; PostgreSQL runtime testing via Docker has not been executed in this environment.
- `qwen2.5:7b-instruct` sometimes hallucinates `search_restaurants` filter names or asks for city when omitted in the prompt text.

## Walkthrough Script (For Video Recording)

1. Open `http://localhost:3000/login` and sign in (or sign up).
2. Open `/profile` and set city `Bengaluru`, diet `vegetarian`, allergen `peanut`, budget `₹500`.
3. Open `/chat` and ask: *"Find open vegetarian restaurants in Bengaluru."*
4. Show the visible MCP tool trace (`search_restaurants`).
5. Inspect a restaurant menu (`get_menu`) and add a safe vegetarian peanut-free dish (e.g., `Mysore Masala Dosa`).
6. Confirm the **Live Cart** updates with exact price and quantity.
7. Run **order preview** (or ask Genie) to verify items, total, address, and ETA.
8. Explicitly click **Place Order** to confirm and place the order.
9. Open `/orders` → `/orders/<order_id>` to verify `PLACED` status and timeline.
10. Trigger one safety guardrail (e.g., attempt to add peanut-containing `Lemon Rice (Regular)` → blocked with `409` allergen restriction).

## AI Usage Log

Development used AI pair programming (Antigravity) alongside human architecture decisions, code review, independent security review, live testing, and final submission verification:

- **Architecture & Planning:** Human-approved phase checkpoints and security boundaries (single-origin CORS, cookie-only high-value approval, direct REST checkout, MCP-only agent tool access).
- **Phase 1 — Foundation & Dataset:** Dataset inspection (`spice_level=0`, 8 prompt-injected descriptions, 9 closed restaurants, overnight hours), FastAPI/SQLAlchemy scaffold, Pydantic-validated idempotent ingestion.
- **Phase 2 — Auth & Commerce APIs:** Argon2id hashing, PyJWT, profile APIs, `POST /api/eval/token`, search/ETA, menus, carts, read-only preview.
- **Phase 3 — Orders & MCP:** Order confirmation/expiry/replay protection, cookie-only high-value approval, lifecycle simulator, Streamable HTTP MCP server with 8 exact tools.
- **Phase 4 — Safety Guardrails:** Fail-closed diet/allergen engine, untrusted description flagging, REST/MCP validation parity tests.
- **Phase 5 — Genie Agent, Frontend & Hardening:** Ollama + MCP orchestrator, SSE streaming, Next.js App Router UI (auth, profile, chat, tool trace, live cart, checkout, approval, orders), G1–G10 safety hardening, cancellation truth guard, and adversarial integration test suites (`389` backend/agent + `42` frontend tests reviewed and verified).
- **Phase 6 — Evaluation & Submission:** Live 25-intent evaluation harness (`scripts/run_eval.py`), `.env.example` absolute SQLite default fix, live functional/high-value verification, `README.md`, `ARCHITECTURE.md`, and final GitHub submission audit.
- **Post-Submission Agent Fixes (`0cf2565`, `116f997`, `01d37c4`):** Schema-accurate `search_restaurants`/`get_menu` prompts and bounded 1-retry read-only invalid-argument recovery; compact top-6 `search_restaurants` LLM projection (~85% smaller, preventing 4,096-token context eviction); server-verified profile context injection, placeholder-city guard, and cross-turn filter isolation (`297` targeted/regression tests passed).
