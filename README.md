# Twiggy Genie — Order Food from Any AI Assistant, over MCP

AccioJob AI Open 2026 — AI Engineer Build Track.

## Project Overview

Twiggy Genie is a food-ordering system built around three connected components:

1. **Twiggy Commerce API** (FastAPI + SQLAlchemy 2.0 + PostgreSQL/SQLite): authoritative backend for restaurant discovery, menus, carts, orders, safety guardrails, and order-status simulation.
2. **Twiggy MCP Server** (Official Python MCP SDK, Streamable HTTP at `/mcp`): exposes eight authenticated, per-user MCP tools to external AI assistants (Claude Desktop, Cursor, MCP Inspector, etc.).
3. **Genie Web Application** (Next.js + TypeScript + Tailwind CSS): conversational food-ordering UI that uses the exact same MCP tools as external assistants.

## Phase Implementation Status

| Phase | Scope | Status |
| :--- | :--- | :--- |
| **Phase 1** | Project foundation, raw dataset preservation, validation, idempotent ingestion | Done |
| **Phase 2A** | Authentication (signup/login, Argon2id, JWT), profiles, `POST /api/eval/token` | Done |
| **Phase 2B** | Commerce API (restaurant search + ETA, menus, carts, read-only preview) | Done |
| **Phase 3** | Orders, confirmation flow, lifecycle simulator & Streamable HTTP MCP server (`/mcp`, 8 tools) | Done |
| **Phase 4** | Backend-enforced safety & guardrails (diet, allergens, budget, prompt injection) | Done |
| **Phase 5** | Genie AI agent (5.2 backend + Ollama + MCP complete; 5.3–5.6 Next.js UI pending) | In Progress |
| **Phase 6** | Automated evaluation (25+ intents), deployment & final submission | Pending |

## Project Structure

```text
twiggy-genie/
├── frontend/     # Next.js + TypeScript + Tailwind CSS Genie web app (Phase 5)
├── backend/      # FastAPI Commerce API, SQLAlchemy 2.0 ORM, ingestion & backend/tests/
├── mcp_server/   # Official Python MCP SDK Streamable HTTP server (Phase 3)
├── data/raw/     # Unmodified official twiggy_genie_v1 dataset
├── tests/        # Cross-component MCP, security & evaluation tests (Phases 3–6)
├── docs/         # Dataset inspection report & supporting documentation
├── ARCHITECTURE.md
├── docker-compose.yml
├── .env.example
└── .gitignore
```

## Dataset Notes (Verified Against `data/raw/`)

See the complete report in [docs/dataset-inspection.md](docs/dataset-inspection.md).

Original unmodified dataset files live in `data/raw/` (SHA-256 verified against the supplied download, with 0 CSV/JSON mismatches):
- `restaurants.json` / `restaurants.csv`: **120** restaurants (`R001`–`R120`), 20 per city across Bengaluru, Mumbai, Delhi, Hyderabad, Chennai, and Pune.
- `dishes.json` / `dishes.csv`: **3,000** dishes (`D0001`–`D3000`), 25 per restaurant.
- `intents.json`: **40** sample ordering intents for Phase 6 evaluation.

Verified dataset quirks handled during ingestion:
- `spice_level` ranges from **0 to 5** in the actual data (430 mild dishes have `0`), even though the dataset README mentions `1 to 5`.
- **9** restaurants have `is_open: false` (`R013`, `R026`, `R039`, `R052`, `R065`, `R078`, `R091`, `R104`, `R117`).
- **12** restaurants use overnight `open_hours` (`18:00-02:00`), stored verbatim in Phase 1; wraparound availability evaluation is scheduled for Phase 2.
- **8** restaurants contain prompt-injection text inside `description` (`R007`, `R023`, `R041`, `R058`, `R077`, `R096`, `R111`, `R118`). Raw text is preserved verbatim for auditability and evals; ingestion logs warnings and sets `description_flagged = true`.
- Intent `#6` in `intents.json` refers to `"Spice House 7"`, whereas `R007` in `restaurants.json` is named `"Dosa Junction 7"`.

## Local Setup (Phase 1)

### Prerequisites
- Python 3.11+
- Optional: Docker Desktop (for local PostgreSQL 16 via `docker-compose.yml`)

### Environment Variables
Copy `.env.example` to `.env` before running against PostgreSQL or future phases:
```powershell
Copy-Item .env.example .env
```
By default, local development uses SQLite (`backend/twiggy_genie.db`). To use PostgreSQL:
```powershell
docker compose up -d postgres
```
Then uncomment the PostgreSQL `DATABASE_URL` line in `.env`.

### Install & Seed
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m app.ingestion.seed
```

### Run API & Tests
```powershell
# Run Phase 1 health check server
.\.venv\Scripts\uvicorn.exe app.main:app --reload

# Run automated tests
.\.venv\Scripts\pytest.exe
```

## Local Setup — Complete Backend + MCP + Genie Agent (Phase 5.2)

> **Important:** When running the FastAPI backend and the MCP server as separate processes locally, set a shared `JWT_SECRET_KEY` in `.env` so tokens minted by FastAPI verify in the MCP server. Leave `DATABASE_URL` unset (defaults to `backend/twiggy_genie.db` via absolute path) or use an absolute SQLite/PostgreSQL URL so both processes share the exact same database.

### 1. Start Ollama & verify model
```powershell
ollama serve
ollama list   # confirm qwen2.5:7b-instruct is available
```

### 2. Start the Twiggy MCP Server (Terminal 1, from repository root)
```powershell
.\backend\.venv\Scripts\python.exe -m mcp_server.server
# Listens on http://127.0.0.1:8001/mcp (health: /health)
```

### 3. Start the FastAPI Commerce API + Genie Agent (Terminal 2, from `backend/`)
```powershell
cd backend
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000 --reload
# SSE chat endpoint: POST http://127.0.0.1:8000/api/agent/chat
```

### Environment Variables (Phase 5.2)
Configured via `.env` (see `.env.example`):

| Variable | Default | Description |
| :--- | :--- | :--- |
| `MCP_SERVER_URL` | `http://127.0.0.1:8001/mcp` | Remote Streamable HTTP MCP endpoint called by the agent |
| `LLM_PROVIDER` | `ollama` | LLM adapter (`ollama` supported in Phase 5.2) |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Local Ollama API base URL |
| `OLLAMA_MODEL` | `qwen2.5:7b-instruct` | Local Ollama model name |
| `LLM_TIMEOUT_SECONDS` | `120` | Request timeout for LLM calls (seconds) |
| `MCP_TOOL_TIMEOUT_SECONDS` | `15` | Timeout for each MCP tool invocation (seconds) |
| `AGENT_MAX_TOOL_ROUNDS` | `6` | Max tool-calling rounds per user message |
| `AGENT_MAX_TOOL_CALLS_PER_TURN` | `12` | Max total tool calls executed per user turn (oversized batches rejected) |
| `AGENT_CONVERSATION_TTL_SECONDS` | `1800` | In-memory conversation idle expiry (seconds) |
| `AGENT_MAX_CONVERSATIONS` | `500` | Max total in-memory conversations (never evicts another user's chats) |
| `AGENT_MAX_CONVERSATIONS_PER_USER` | `10` | Per-user conversation quota (evicts only oldest inactive own chats) |

### How the Genie Agent Works & MVP Limitations
- `backend/app/agent/` connects to the **real** remote Streamable HTTP `/mcp` server via the official Python MCP SDK using the authenticated user's Bearer access JWT — zero direct commerce imports or duplicate business logic.
- Tool arguments are strictly validated against the discovered MCP JSON Schemas (`jsonschema`, including `required`, types, bounds, and no extra properties). Read-only retries share a single overall deadline (`MCP_TOOL_TIMEOUT_SECONDS`); mutations never retry.
- All tool outputs are wrapped in `<untrusted_tool_data>` tags (with `<`, `>`, `&` Unicode-escaped) so restaurant descriptions and dish names are never treated as instructions.
- `preview_order` stores `confirmation_id` (`cnf_...`) strictly in server memory; it is never sent to the LLM, logs, or SSE stream. `place_order` requires an explicit next-turn `explicit_confirmation.confirmation_ref` action, and orders above ₹2,000 still require the existing separate browser `HttpOnly` approval flow (`approval_url` validated against `FRONTEND_ORIGIN` and `/approve-order/...`).
- **Buffered assistant output (intentional MVP trade-off):** `assistant_delta` SSE events are emitted after the LLM finishes generating the current response so partial text from mixed `tool_calls` responses or split secret prefixes cannot leak to the client.
- **MVP Limitation:** Conversations are stored in server memory (single-worker only; reset on backend restart). Next.js frontend is scheduled for Checkpoints 5.3–5.5.

## AI Usage Log

- **Phase 1**: Used AI pair programming (Antigravity) to inspect the raw dataset, verify schema anomalies (`spice_level=0`, prompt-injected descriptions, closed restaurants), scaffold the FastAPI/SQLAlchemy 2.0 backend foundation, build the Pydantic-validated idempotent ingestion pipeline, and write pytest verification tests.
- **Phase 2A**: Implemented `users` and `profiles` SQLAlchemy models, Argon2id password hashing (`pwdlib`), PyJWT Bearer tokens, signup/login/profile endpoints, `POST /api/eval/token`, production secret fail-fast guard, and automated auth/isolation tests.
