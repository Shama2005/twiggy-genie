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
| **Phase 4** | Backend-enforced safety & guardrails (diet, allergens, budget, prompt injection) | Pending |
| **Phase 5** | Genie AI agent & Next.js web interface | Pending |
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

## AI Usage Log

- **Phase 1**: Used AI pair programming (Antigravity) to inspect the raw dataset, verify schema anomalies (`spice_level=0`, prompt-injected descriptions, closed restaurants), scaffold the FastAPI/SQLAlchemy 2.0 backend foundation, build the Pydantic-validated idempotent ingestion pipeline, and write pytest verification tests.
- **Phase 2A**: Implemented `users` and `profiles` SQLAlchemy models, Argon2id password hashing (`pwdlib`), PyJWT Bearer tokens, signup/login/profile endpoints, `POST /api/eval/token`, production secret fail-fast guard, and automated auth/isolation tests.
