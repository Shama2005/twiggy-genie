# Twiggy Genie — Architecture

> Status: **Phase 2A (Auth & User Profiles)**. `restaurants`, `dishes`, `users`, and `profiles` tables plus validated ingestion, Argon2id password hashing, JWT auth, profile endpoints, and `POST /api/eval/token` are implemented. Cart, confirmation, order, MCP server, and Genie Agent components below are planned for Phases 2B–5.

## 1. High-Level System Architecture

```mermaid
flowchart LR
    External["External AI Assistants<br/>(Claude, ChatGPT, Cursor, MCP Inspector)"] -->|"Streamable HTTP /mcp<br/>Bearer Token"| MCP["mcp_server/<br/>Twiggy MCP Server<br/>(Official Python MCP SDK)"]
    Browser["User Browser"] --> Web["frontend/<br/>Genie Web App<br/>(Next.js + TS + Tailwind)"]
    Web -->|"REST / SSE<br/>Chat + Live Cart + Auth"| Agent["Genie AI Agent<br/>(LLM + Tool Calling)"]
    Web -->|"Auth & Profile REST"| API["backend/<br/>Twiggy Commerce API<br/>(FastAPI + Guardrails)"]
    Agent -->|"Streamable HTTP /mcp<br/>Bearer Token"| MCP
    MCP -->|"Calls Shared Commerce Layer<br/>(No Duplicate Business Logic)"| API
    API -->|"SQLAlchemy 2.0 ORM"| DB[("PostgreSQL (prod / Docker)<br/>SQLite (local dev fallback)")]
```

## 2. How Components Communicate

```mermaid
sequenceDiagram
    actor User
    participant Web as Genie Web App (Next.js)
    participant Agent as Genie AI Agent
    participant MCP as MCP Server (/mcp)
    participant API as Commerce API + Guardrails
    participant DB as Database (PostgreSQL)

    User->>Web: "Find veg paneer dishes under ₹350"
    Web->>Agent: Send message + user Bearer token
    Agent->>MCP: call_tool("search_restaurants", ...) + Bearer token
    MCP->>API: Authenticate token & query restaurants
    API->>DB: SQLAlchemy filtered SELECT
    DB-->>API: Matching rows
    API-->>MCP: Structured JSON (untrusted description isolated as data)
    MCP-->>Agent: Typed tool result
    Agent-->>Web: Reply + visible tool-call trace
    Web-->>User: Show options & ask clarifying/confirmation step

    User->>Web: "Preview order" -> then explicit "Yes, place it"
    Agent->>MCP: preview_order -> returns single-use confirmation_id
    MCP->>API: Snapshot cart items, total, expiry, user_id
    API->>DB: Persist confirmation token
    Agent->>Web: Display preview and wait for explicit approval
    User->>Web: "Yes"
    Agent->>MCP: place_order(confirmation_id)
    MCP->>API: Re-validate open status, diet, allergens, budget, token binding
    API->>DB: Transaction: consume token, create order, clear cart
```

**Single source of truth**: External AI assistants and the Genie web app both hit the **exact same `/mcp` endpoint** and 8 tools. The MCP server is a thin protocol adapter; all business rules, safety guardrails, pricing calculations, confirmation checks, and DB transactions live inside the Commerce API / backend service layer.

## 3. Entity-Relationship Diagram

Tables `RESTAURANTS` and `DISHES` are **implemented in Phase 1**; `USERS` and `PROFILES` are **implemented in Phase 2A**. Remaining tables are **planned for Phases 2B–3**.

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

    RESTAURANTS {
        string id PK "R001..R120 [Phase 1]"
        string name
        string city
        string cuisine
        text description "Untrusted raw text"
        bool description_flagged "Scan telemetry only"
        json description_flag_reasons
        float lat
        float lng
        float rating "0..5"
        string open_hours "HH:MM-HH:MM"
        bool is_open
        int price_band "1..4"
        datetime created_at
        datetime updated_at
    }

    DISHES {
        string id PK "D0001..D3000 [Phase 1]"
        string restaurant_id FK "-> restaurants.id"
        string name
        string veg_type "veg | egg | nonveg"
        bool jain_friendly
        int spice_level "0..5 (verified)"
        json allergens "Explicit list"
        bool allergens_known "Fail-closed flag"
        int price "INR, >0"
        int prep_minutes ">0"
        float rating "0..5"
        datetime created_at
        datetime updated_at
    }

    USERS {
        string id PK "UUID4 string [Phase 2A]"
        string email UK "Lowercase normalized"
        string password_hash "Argon2id hash"
        bool is_eval_user
        datetime created_at
        datetime updated_at
    }

    PROFILES {
        string user_id PK_FK "-> users.id [Phase 2A]"
        string name
        string city
        text delivery_address
        float lat "Nullable"
        float lng "Nullable"
        string diet "veg | jain | eggetarian | nonveg"
        json allergens
        float default_budget "INR, >0"
        datetime updated_at
    }

    CARTS {
        uuid id PK "[Planned Phase 2]"
        uuid user_id FK "-> users.id"
        string restaurant_id FK "-> restaurants.id"
        string status "ACTIVE | ORDERED | CLEARED"
        int version "Invalidates old previews"
        datetime updated_at
    }

    CART_ITEMS {
        uuid id PK "[Planned Phase 2]"
        uuid cart_id FK "-> carts.id"
        string dish_id FK "-> dishes.id"
        int quantity ">0"
        int unit_price_snapshot "INR"
    }

    ORDER_CONFIRMATIONS {
        string id PK "Opaque single-use token [Planned Phase 3]"
        uuid user_id FK "-> users.id"
        uuid cart_id FK "-> carts.id"
        int cart_version
        int total_amount "INR"
        string cart_hash "Exact contents digest"
        datetime expires_at
        datetime used_at "Nullable; single-use"
    }

    ORDERS {
        uuid id PK "[Planned Phase 3]"
        uuid user_id FK "-> users.id"
        string restaurant_id FK "-> restaurants.id"
        string status "PLACED..DELIVERED | CANCELLED"
        int total_amount "INR"
        int eta_minutes "prep + travel"
        text delivery_address_snapshot
        datetime created_at
    }

    ORDER_ITEMS {
        uuid id PK "[Planned Phase 3]"
        uuid order_id FK "-> orders.id"
        string dish_id FK "-> dishes.id"
        string dish_name_snapshot
        int quantity
        int unit_price_snapshot
    }

    ORDER_STATUS_EVENTS {
        uuid id PK "[Planned Phase 3]"
        uuid order_id FK "-> orders.id"
        string status
        datetime occurred_at
    }
```

## 4. Initial Database Schema Summary

- **Implemented (Phase 1)**: `restaurants` and `dishes` in [backend/app/db/models.py](backend/app/db/models.py) with `CHECK` constraints (`rating`, `price_band`, `lat`, `lng`, `veg_type`, `spice_level` 0–5, positive `price`/`prep_minutes`), foreign key `dishes.restaurant_id -> restaurants.id` (`ON DELETE CASCADE`), and indexes on common search/filter columns (`city`, `cuisine`, `rating`, `is_open`, `price_band`, `veg_type`, `jain_friendly`, `price`).
- **Implemented (Phase 2A)**: `users` and `profiles` in [backend/app/db/models.py](backend/app/db/models.py) using portable UUID4 `String(36)` primary keys, unique lowercase email index, Argon2id `password_hash`, `1:1` FK `profiles.user_id -> users.id` (`ON DELETE CASCADE`), `CHECK` constraints on `diet`, `default_budget > 0`, `lat`, and `lng`.
- **Planned (Phases 2B–3)**: `carts`, `cart_items`, `order_confirmations`, `orders`, `order_items`, `order_status_events`.
  - Notice `ORDER_ITEMS` stores `dish_name_snapshot` and `unit_price_snapshot` so historical receipts never change if menu prices are later updated.
  - Notice `ORDER_CONFIRMATIONS` binds `user_id`, `cart_id`, `cart_version`, `cart_hash`, `total_amount`, `expires_at`, and `used_at` so `place_order` cannot be replayed or used after cart edits.

## 5. Repository Structure

| Folder | Purpose |
| :--- | :--- |
| `backend/` | FastAPI Commerce API, SQLAlchemy 2.0 ORM, Pydantic schemas, dataset ingestion (`backend/app/ingestion/`), unit/integration tests (`backend/tests/`). |
| `mcp_server/` | Remote Streamable HTTP MCP server (Phase 3) — thin adapter calling the shared Commerce API. |
| `frontend/` | Next.js + TypeScript + Tailwind CSS Genie web app (Phase 5). |
| `data/raw/` | Unmodified copy of the official `twiggy_genie_v1` dataset. |
| `tests/` | Cross-component MCP, security, and end-to-end evaluation tests (Phases 3–6). |
| `docs/` | Dataset inspection report and supporting design documentation. |

## 6. Key Design Decisions & Trade-offs

1. **Preserve original IDs (`R001`–`R120`, `D0001`–`D3000`)**
   - Automated tests query exact IDs (`R001`, `D0001`). Keeping them as primary keys eliminates translation bugs.
2. **Separate `restaurants` and `dishes` tables (Normalized 1:N schema)**
   - Avoids repeating restaurant metadata (name, city, address, open status) 25 times per restaurant. Updating `is_open` happens in one row atomically, preventing inconsistent availability across dishes.
3. **SQLAlchemy 2.0 supporting PostgreSQL + SQLite**
   - Production/Docker target is PostgreSQL 16 (`docker-compose.yml`). SQLite is enabled as a zero-setup local dev/test fallback because Docker Desktop daemon is currently stopped on this machine.
   - SQLite explicitly runs `PRAGMA foreign_keys=ON` on connect so foreign-key integrity matches PostgreSQL.
   - Trade-off: Using portable `JSON` columns instead of Postgres-only `ARRAY`/`GIN` avoids dialect lock-in while remaining fast for 120 restaurants / 3,000 dishes.
4. **Preserve untrusted descriptions + flag separately**
   - Raw prompt-injected text is preserved in `data/raw/` and the DB so Phase 6 prompt-injection evaluations test real payloads.
   - Regex flagging (`description_flagged`) is **telemetry only** — deterministic backend guardrails (not regexes or prompts) enforce all safety rules.
5. **Explicit `allergens_known` boolean**
   - Distinguishes *"confirmed empty (`[]`)"* from *"missing/unknown (`None`)"* so Phase 4 can fail closed.
6. **Transactional, idempotent ingestion with strict error reporting**
   - `load_and_validate_dataset()` validates every record, collects all errors (never silently drops malformed rows), and raises `DatasetValidationError`.
   - `ingest_dataset()` validates the entire dataset before writing, then upserts inside a single transaction with explicit rollback on failure so re-runs neither duplicate nor partially load data.
7. **Raw `open_hours` storage in Phase 1**
   - `open_hours` is format-validated (`HH:MM-HH:MM`) and preserved verbatim, including overnight ranges like `18:00-02:00`. Time-of-day wraparound evaluation is intentionally deferred to Phase 2 (Commerce API availability checks).
8. **Separate `mcp_server/` from `backend/`**
   - Keeps MCP transport concerns decoupled from business logic. Trade-off: slightly more wiring in Phase 3, but dramatically cleaner testing, security boundaries, and zero duplicated logic.
