# Twiggy Genie

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![MCP](https://img.shields.io/badge/MCP-Streamable%20HTTP-5865F2)](https://modelcontextprotocol.io/)
[![Ruff](https://img.shields.io/badge/linted%20with-Ruff-D7FF64?logo=ruff&logoColor=black)](https://docs.astral.sh/ruff/)

**[Live demo](https://twiggy-genie-dmt0.onrender.com)** · [GitHub repository](https://github.com/Sushit-prog/twiggy-genie)

## What Twiggy Genie does

An MCP-powered food ordering assistant with a conversational web UI, real PostgreSQL 16 persistence, and strict dietary, allergen and budget enforcement.<br>
Every order requires a signed, single-use confirmation preview and explicit user approval before placement.<br>
One FastAPI service exposes REST, Streamable HTTP MCP tools, an SSE agent and an automatic order lifecycle simulator, deployable on Render's free tier with Neon.

## Features

- **Accounts and eval profiles** — `POST /api/auth/signup` (email, password, diet, allergens, city, delivery address, budget) and `POST /api/auth/login` issue HMAC-SHA256 bearer tokens; passwords are stored as salted `scrypt` hashes. `POST /api/eval/token` still provisions disposable evaluation profiles.
- **Conversational web UI** — static vanilla HTML/CSS/JS at `/ui/` (no npm build), with signup/login and eval-profile modes, streamed SSE turns, tool traces, live cart quantity/remove controls, approval gates, order tracking and manual lifecycle advance.
- **Genie agent** — deterministic intent parsing by default, with switchable `openai`, `openai_compatible` or `google`/`gemini` providers and safe fallback to deterministic parsing. A deterministic safety controller enforces all policy and approval gates regardless of the LLM.
- **Remote MCP server** — eight typed tools over Streamable HTTP at `/mcp`, authenticated by the same bearer tokens as REST. The agent uses the official Python MCP client over real HTTP; cart edits and lifecycle advance use existing REST endpoints where no MCP tool exists.
- **Dietary and delivery policy** — four diets (`veg`, `jain`, `eggetarian`, `nonveg`), seven allergens, profile budget and city scoping, single-restaurant carts, and Haversine-based ETA approximation.
- **Secure order confirmation** — signed, user-bound, expiring, single-use confirmation tokens backed by cart fingerprints and atomic database redemption.
- **Database security boundary** — PostgreSQL 16 with `twiggy_owner`, `twiggy_maintenance` and least-privilege `twiggy_app` roles, `SECURITY DEFINER` write functions with pinned `search_path`, and triggers enforcing immutability and confirmation/order integrity.
- **Automatic order lifecycle simulator** — background task started in the FastAPI lifespan advances confirmed orders `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` on `TWIGGY_SIM_STEP_SECONDS` (default 20 s); manual advance and pre-preparation cancellation remain available.
- **Dataset audit** — 11 deterministic integrity checks and a static prompt-injection scan over the unmodified supplied dataset, producing a byte-identical `reports/dataset_audit.json`.

## Architecture

- **Web UI** (`src/twiggy_genie/web/`) — served at `/ui/`, with `/` redirecting to `/ui/`; stores the bearer token and session ID in `sessionStorage`.
- **Genie Agent** (`src/twiggy_genie/agent/`, routes in `src/twiggy_genie/api/routes_agent.py`) — `/api/genie/*` endpoints, per-session in-memory state with locks, SSE streaming and idempotent turns. Calls `/mcp` over Streamable HTTP with the caller's token, and uses `/api/cart/*` and `/api/orders/{id}/advance` over REST for no-MCP-tool edits.
- **MCP Server** (`src/twiggy_genie/mcp/`) — mounted at `/mcp` on the same FastAPI app. `TwiggyTokenVerifier` authenticates every HTTP request before MCP initialization or tool execution; sessions are bound to the creating token identity. Tools call commerce services directly (no internal HTTP loopback).
- **REST Commerce API** (`src/twiggy_genie/api/`) — `/api/auth/*`, `/api/eval/token`, `/api/cities`, `/api/cuisines`, `/api/restaurants/*`, `/api/dishes/*`, `/api/cart/*`, `/api/orders/*`, plus `/health` and `/docs`. Runtime requests connect as `twiggy_app` via `APP_DATABASE_URL`.
- **PostgreSQL 16** (`alembic/versions/0001_initial_schema.py`–`0005_user_auth.py`, `src/twiggy_genie/db/`, `src/twiggy_genie/commerce/`, `src/twiggy_genie/services/`) — 12 ORM tables, frozen P2 confirmation services, hardened SECURITY DEFINER SQL functions and integrity triggers. Alembic/`twiggy-db init` and `twiggy-db seed` use `DATABASE_URL`; the background simulator uses the app session factory.

```mermaid
flowchart LR
    Browser["Browser<br/>Static UI at /ui/"] -->|"HTTP + SSE"| FastAPI

    subgraph Service["Single FastAPI process (uvicorn)"]
        FastAPI["FastAPI app<br/>api/app.py"]
        REST["Auth and REST API<br/>api/routes_*.py"]
        Agent["Genie Agent<br/>agent/executor.py"]
        MCP["MCP Server<br/>mcp/server.py<br/>/mcp"]
        Sim["Order Simulator<br/>commerce/simulator.py"]

        FastAPI --> REST
        FastAPI --> Agent
        FastAPI --> MCP
        FastAPI --> Sim
        Agent -->|"Streamable HTTP MCP<br/>bearer token"| MCP
        Agent -->|"REST cart edits and<br/>lifecycle advance"| REST
    end

    REST --> Commerce["Commerce & Confirmation Services<br/>commerce/*, services/*"]
    MCP -->|"direct service calls"| Commerce
    Sim --> Commerce

    Commerce -->|"APP_DATABASE_URL<br/>twiggy_app: SELECT + EXECUTE"| DBFuncs
    DBFuncs["PostgreSQL 16<br/>SECURITY DEFINER functions<br/>owned by twiggy_owner"]
    DBFuncs --> Tables["12 tables + integrity triggers<br/>carts, orders, order_confirmations,<br/>order_lifecycle_events, user_credentials, ..."]

    Alembic["Alembic / twiggy-db init & seed<br/>DATABASE_URL: owner role"] --> Tables
```

### MCP tools

| Tool | Inputs | Behaviour |
| --- | --- | --- |
| `search_restaurants` | optional `city`, `cuisine`, `diet`, `exclude_allergens`, `min_rating`, `max_price_band`, `max_eta_minutes`, `include_closed`, `delivery_lat`, `delivery_lng`, `limit`, `offset` | Discover profile-scoped restaurants; filters can only narrow results, and ETA requires both delivery coordinates. |
| `get_menu` | `restaurant_id`; optional `diet`, `exclude_allergens`, `delivery_lat`, `delivery_lng`, `max_eta_minutes` | Return a restaurant and policy-filtered dishes; descriptions are untrusted data, and `max_eta_minutes` requires both coordinates. |
| `add_to_cart` | `dish_id`, `quantity` (1–99) | Add a dish using catalog names and prices after diet, allergen, budget and single-restaurant checks. |
| `view_cart` | optional `delivery_lat`, `delivery_lng` | Return the owned cart with items, prices, totals, restaurant info and optional ETA. |
| `preview_order` | optional `delivery_lat`, `delivery_lng` | Return a cart summary and signed `confirmation_id` with `requires_explicit_user_approval`; does not place an order. |
| `place_order` | `confirmation_id` (max 256 chars), optional `confirmation_token` | Atomically redeem a valid signed confirmation after explicit approval, enforcing ownership, expiry, single use, fingerprint, cart version and policy. |
| `track_order` | `order_id` (UUID) | Return status, totals, item snapshots and lifecycle events for an owned order. |
| `cancel_order` | `order_id` (UUID) | Cancel an owned order only while it is still `PLACED` or `ACCEPTED`. |

### MCP client configuration

Any Streamable HTTP MCP client works with the `/mcp` URL and the bearer token from `POST /api/auth/login` or `POST /api/eval/token`:

```json
{
  "mcpServers": {
    "twiggy-genie": {
      "type": "streamable-http",
      "url": "http://127.0.0.1:8000/mcp",
      "headers": {
        "Authorization": "Bearer <TOKEN>"
      }
    }
  }
}
```

## Secure order confirmation

1. **Preview generation** — `POST /api/cart/preview` or MCP `preview_order` calls the frozen `public.cart_preview(...)` function to recompute trusted totals, `cart_version`, `currency`, item snapshots and a `cart_fingerprint` (SHA-256 over cart ID, restaurant, version, item IDs, quantities, names, prices and currency). No order is created.
2. **Signed confirmation issuance** — `POST /api/orders/confirm` or MCP `preview_order` calls `public.issue_confirmation(...)` to insert one `order_confirmations` row containing the UUID, `user_id`, `cart_id`, `cart_version`, `cart_fingerprint`, `key_id`, computed `token_hash` (SHA-256 of the peppered token) and `expires_at`. The raw token is `v1.<key_id>.<uuid>.<nonce>` with a 32-byte nonce; it is returned as `confirmation_id` (and `confirmation_token` on REST/MCP) but never stored. The stored hash is never exposed to clients or SQL wrappers.
3. **User binding and expiry** — ownership is bound to the authenticated bearer-token identity; tool arguments cannot supply `user_id`, `cart_id`, prices or dish names. `TWIGGY_CONFIRMATION_TTL_SECONDS` is server-capped at 1–900 seconds (default 600). Key rotation uses `TWIGGY_CONFIRMATION_PEPPERS` and `TWIGGY_ACTIVE_CONFIRMATION_KEY_ID`.
4. **Explicit approval** — the agent keeps the confirmation server-side, shows the preview summary in the UI and calls `place_order` only after an explicit approval (`action_id`, `kind="order"`). Previews above ₹2,000 require a separate `kind="high_value"` approval first. The MCP server validates the backend confirmation capability but cannot prove human approval.
5. **Atomic redemption and order creation** — `POST /api/orders` or MCP `place_order` parses the signed ID and passes only the UUID, key ID, computed token hash and authenticated user ID to `public.redeem_confirmation_with_policy(...)`. In one transaction it locks the cart `FOR UPDATE` and profile `FOR SHARE`, checks ownership, `used_at`, `revoked_at`, expiry, `cart_fingerprint`/`cart_version` and final diet/allergen/budget policy, marks the confirmation `used_at` and calls frozen `public.redeem_confirmation(...)` to create the order and its initial `PLACED` lifecycle event.
6. **Database-enforced guarantees** — `order_confirmations` enforces hex formats for `token_hash` and `cart_fingerprint`, `expires_at > created_at`, unique `token_hash`, unique `(cart_id, cart_version)`, and composite foreign keys `(cart_id, user_id)` and `(id, user_id)`. `tg_order_confirmations_immutable` forbids DELETE, freezes snapshot columns and allows `used_at`/`revoked_at` only one-way from NULL; a confirmation cannot be both used and revoked. Triggers also require a redeemed, unrevoked confirmation for every order (`tg_orders_require_redeemed_confirmation`), forbid order/item mutation and deletion (`tg_orders_update_guard`, `tg_orders_delete_guard`, `tg_order_items_immutable`, `tg_order_items_total`), and maintain cart versions and fingerprints (`tg_carts_guard`, `tg_cart_items_guard`, `tg_cart_items_sync`). All functions are owned by `twiggy_owner` with `SET search_path = pg_catalog, pg_temp`, `EXECUTE` revoked from `PUBLIC`, and `twiggy_app` limited to `SELECT` (excluding `order_confirmations.token_hash` via column-level grants) plus `EXECUTE` on intended API functions.

```mermaid
sequenceDiagram
    actor User
    participant UI as Web UI (/ui/)
    participant Agent as Genie Agent
    participant MCP as MCP Server (/mcp)
    participant DB as PostgreSQL 16

    User->>UI: Ask to preview order
    UI->>Agent: POST /api/genie/sessions/{id}/messages (SSE)
    Agent->>MCP: preview_order (bearer token)
    MCP->>DB: cart_preview + issue_confirmation<br/>(cart_version, cart_fingerprint, key_id, token_hash, expires_at)
    DB-->>MCP: signed confirmation_id
    MCP-->>Agent: preview + requires_explicit_user_approval
    Agent-->>UI: SSE preview / approval_required
    Note over Agent,UI: Confirmation stays server-side; no order exists yet.<br/>Orders above ₹2,000 require high_value approval first.

    User->>UI: Explicit "Approve order"
    UI->>Agent: POST .../approve (action_id, kind=order)
    Agent->>MCP: place_order(confirmation_id)
    MCP->>DB: redeem_confirmation_with_policy<br/>(ownership, used_at, revoked_at, expiry, fingerprint, policy)
    DB->>DB: set used_at once; create order + PLACED event atomically
    DB-->>MCP: order_id, status, totals, items
    MCP-->>Agent: order result
    Agent-->>UI: SSE order event
    Note over DB: Simulator advances PLACED → ACCEPTED → PREPARING →<br/>OUT_FOR_DELIVERY → DELIVERED every TWIGGY_SIM_STEP_SECONDS.
```

## Technology stack

| Layer | Technology |
| --- | --- |
| Language / tooling | Python 3.11+, [uv](https://docs.astral.sh/uv/), Ruff |
| API / server | FastAPI, Uvicorn, Pydantic v2 |
| Database | PostgreSQL 16, SQLAlchemy 2 (asyncio), asyncpg, Alembic |
| MCP | Official Python `mcp` SDK (`mcp[cli]>=1.23.0`, resolved to 2.4.1 in `uv.lock`), `httpx2` |
| Agent / HTTP | `httpx` (runtime), Server-Sent Events, deterministic parser + optional OpenAI/Google-compatible LLM |
| Frontend | Vanilla HTML, CSS and JavaScript (no Node build step) |
| Testing | pytest, pytest-asyncio, real Streamable HTTP MCP client |
| Deployment | Render free web service (`render.yaml`, `scripts/start.sh`), Neon PostgreSQL 16 |

## Local development setup (Windows PowerShell)

Prerequisites: Python 3.11+, [uv](https://docs.astral.sh/uv/), Docker Desktop (PostgreSQL 16) or a Neon PostgreSQL 16 database.

1. **Install dependencies and configure secrets**

```powershell
uv sync --extra dev
Copy-Item .env.example .env
```

Replace the placeholder passwords and secrets in `.env`. `.env` and other `.env.*` files (except `.env.example`) are gitignored; never commit credentials. The supplied dataset lives in `data/twiggy_genie_v1/`; override it with `TWIGGY_DATA_DIR` or `twiggy-db seed --data-dir`.

2. **Start PostgreSQL 16**

```powershell
docker compose up -d
docker compose ps
```

`compose.yaml` runs `postgres:16` on `${POSTGRES_PORT:-5432}` (5432 in `.env.example`) with volume `twiggy_pgdata` and a `pg_isready` healthcheck.

3. **Provision database roles before the first migration**

Migration `0002` requires `twiggy_app` to be a dedicated `LOGIN` role without elevated attributes and not a member of `twiggy_owner`. On the local Docker superuser, run the following once (replace `<POSTGRES_USER>`, `<POSTGRES_DB>` and `<strong-app-password>` with your own values):

```powershell
@"
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'twiggy_owner') THEN
        CREATE ROLE twiggy_owner NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'twiggy_maintenance') THEN
        CREATE ROLE twiggy_maintenance NOLOGIN;
    END IF;
END $$;
CREATE ROLE twiggy_app LOGIN PASSWORD '<strong-app-password>'
    NOCREATEROLE NOCREATEDB NOINHERIT;
GRANT USAGE, CREATE ON SCHEMA public TO twiggy_owner;
GRANT USAGE ON SCHEMA public TO twiggy_app, twiggy_maintenance;
"@ | docker compose exec -T postgres psql -U <POSTGRES_USER> -d <POSTGRES_DB> -v ON_ERROR_STOP=1
```

If `twiggy_app` already exists, rotate its password with `ALTER ROLE twiggy_app PASSWORD '<new-password>';` instead of dropping and recreating it.

4. **Migrate, seed and smoke-test**

```powershell
uv run twiggy-db init
uv run twiggy-db seed
uv run twiggy-db smoke
uv run alembic check
```

`twiggy-db init` applies Alembic migrations to head via `DATABASE_URL`; `twiggy-db seed` validates and idempotently upserts the 120 restaurants and 3,000 dishes; `twiggy-db smoke` reads one `restaurants` row via `APP_DATABASE_URL` as `twiggy_app`. `DATABASE_URL` must be a PostgreSQL URL (`postgresql+asyncpg://...`; plain `postgresql://` is normalized); other backends are rejected.

5. **Start the single service**

```powershell
uv run uvicorn twiggy_genie.api.app:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/ui/` for the chat UI, `http://127.0.0.1:8000/docs` for REST docs, `http://127.0.0.1:8000/health` for the health check, and `http://127.0.0.1:8000/mcp` for Streamable HTTP MCP. Startup calls `validate_startup_config()` and fails fast on missing URLs, a `TWIGGY_AUTH_SECRET` shorter than 32 characters, missing/short confirmation peppers, invalid TTLs or invalid LLM provider configuration.

## Neon PostgreSQL setup

Create a Neon PostgreSQL **16** project and connect to the target database as `neondb_owner`. Run this once before deploying (replace `<strong-app-password>` out of band):

```sql
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'twiggy_owner') THEN
        CREATE ROLE twiggy_owner NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'twiggy_maintenance') THEN
        CREATE ROLE twiggy_maintenance NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'twiggy_app') THEN
        CREATE ROLE twiggy_app NOLOGIN;
    END IF;
END $$;
ALTER ROLE twiggy_app LOGIN PASSWORD '<strong-app-password>'
    NOCREATEROLE NOCREATEDB NOINHERIT;
GRANT twiggy_owner TO neondb_owner WITH INHERIT TRUE, SET TRUE;
GRANT USAGE, CREATE ON SCHEMA public TO twiggy_owner;
GRANT USAGE ON SCHEMA public TO twiggy_app, twiggy_maintenance;
```

| Role | Attributes | Responsibility |
| --- | --- | --- |
| `twiggy_owner` | `NOLOGIN` | Owns tables, indexes and `SECURITY DEFINER` functions; inherited and settable by `neondb_owner` so migrations can `SET LOCAL ROLE twiggy_owner`. |
| `twiggy_maintenance` | `NOLOGIN` | Reserved maintenance role with `USAGE` on `public`; not used by the runtime app or migrations. |
| `twiggy_app` | `LOGIN`, `NOCREATEROLE NOCREATEDB NOINHERIT` | Least-privilege runtime role: `SELECT` on allowed tables/columns and `EXECUTE` only on intended SQL API functions. Must **not** be a member of `twiggy_owner`. |

`GRANT twiggy_owner TO neondb_owner` is required because migrations `0002`–`0005` preflight `pg_has_role(current_user, 'twiggy_owner', 'USAGE')` and `SET LOCAL ROLE twiggy_owner`. Do not include `NOSUPERUSER` or `NOBYPASSRLS` in `ALTER ROLE` when running as `neondb_owner`: PostgreSQL 16 requires `SUPERUSER` to change those attributes, and roles created by a non-superuser already have them disabled. To rotate the runtime password, run `ALTER ROLE twiggy_app PASSWORD '<new-password>';` and update `APP_DATABASE_URL` — no role recreation is needed.

Use `DATABASE_URL` (`neondb_owner` / owner role) for `twiggy-db init` and `twiggy-db seed`, and `APP_DATABASE_URL` (`twiggy_app`) for runtime requests.

## Environment variables

Use `.env.example` as the template; never commit real values. Startup validation checks the required ones.

| Variable | Required | Purpose / default |
| --- | --- | --- |
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_PORT` | Local Docker | `compose.yaml` superuser credentials and database (port defaults to `5432`). |
| `DATABASE_URL` | Yes (migrations) | PostgreSQL async URL for Alembic, `twiggy-db init` and `twiggy-db seed`. |
| `APP_DATABASE_URL` | Yes (runtime) | `twiggy_app` connection used by REST, MCP, agent and simulator. |
| `TWIGGY_TEST_DATABASE_URL` | Integration tests | PostgreSQL 16 URL for disposable test databases. |
| `TWIGGY_TEST_APP_DATABASE_URL` | Integration tests | `twiggy_app` URL for runtime permission checks. |
| `TWIGGY_AUTH_SECRET` | Yes | HMAC-SHA256 secret (≥ 32 chars) shared by REST and MCP bearer tokens. |
| `TWIGGY_AUTH_TOKEN_TTL_SECONDS` | No | Bearer token lifetime in seconds (positive integer, default `86400`). |
| `TWIGGY_CONFIRMATION_PEPPERS` | Yes | JSON map of key ID → pepper string (each ≥ 32 chars), e.g. `{"k1":"<32+ chars>"}`. |
| `TWIGGY_ACTIVE_CONFIRMATION_KEY_ID` | If >1 pepper | Active key ID; must exist in `TWIGGY_CONFIRMATION_PEPPERS`. |
| `TWIGGY_CONFIRMATION_TTL_SECONDS` | No | Confirmation lifetime, 1–900 seconds (default `600`). |
| `TWIGGY_SIM_STEP_SECONDS` | No | Background simulator interval in seconds (default `20.0`, minimum `0.05`). |
| `TWIGGY_DATA_DIR` | No | Dataset directory override (default `data/twiggy_genie_v1`). |
| `TWIGGY_MCP_URL` | No | Remote Streamable HTTP MCP endpoint (default `http://127.0.0.1:$PORT/mcp`). |
| `TWIGGY_API_BASE_URL` | No | REST base URL for agent cart/lifecycle calls (default `http://127.0.0.1:$PORT`). |
| `TWIGGY_LLM_PROVIDER` | No | `deterministic` (default), `openai`, `openai_compatible`, `google` or `gemini`. |
| `TWIGGY_LLM_BASE_URL`, `TWIGGY_LLM_MODEL`, `TWIGGY_LLM_API_KEY` | Live LLM | Endpoint, model and key for the selected provider. `google` defaults to `gemini-2.5-flash`, `openai` to `gpt-4o-mini`. |
| `TWIGGY_LLM_TIMEOUT_SECONDS` | No | LLM intent-parsing timeout (default `20`). |
| `TWIGGY_LLM_INPUT_COST_PER_MILLION`, `TWIGGY_LLM_OUTPUT_COST_PER_MILLION` | No | Optional USD per-million-token rates; cost stays `null` when unset or unused. |
| `OPENAI_API_KEY`, `GOOGLE_API_KEY`, `GEMINI_API_KEY` | Optional | Fallback provider keys for `openai` / `google`. |

## Render deployment

`render.yaml` defines one Python web service (`twiggy-genie`) on the **free** plan in `singapore`:

- `buildCommand: "uv sync"`
- `startCommand: "bash scripts/start.sh"` — runs `twiggy-db init`, `twiggy-db seed`, then `uvicorn twiggy_genie.api.app:app --host 0.0.0.0 --port "$PORT"`.
- `healthCheckPath: /health` — returns `{"status": "ok"}`.
- `PORT=8000`, `TWIGGY_CONFIRMATION_TTL_SECONDS=600`, `TWIGGY_AUTH_TOKEN_TTL_SECONDS=86400` are set in the blueprint; `DATABASE_URL`, `APP_DATABASE_URL`, `TWIGGY_AUTH_SECRET`, `TWIGGY_CONFIRMATION_PEPPERS`, `TWIGGY_ACTIVE_CONFIRMATION_KEY_ID` and the `TWIGGY_LLM_*` variables are `sync: false` and must be supplied in the Render dashboard.

Steps:

1. Set up Neon PostgreSQL 16 roles as described above.
2. Connect the repo in Render and use `render.yaml`.
3. Fill in the non-sync environment variables (set `TWIGGY_LLM_PROVIDER=deterministic` unless a live LLM key is configured).
4. Deploy; startup validates configuration and migrates/seeds automatically. Internal agent MCP/API URLs default to `127.0.0.1:$PORT`.

The live demo is at https://twiggy-genie-dmt0.onrender.com. On Render's free tier the service sleeps when idle, so the **first request after idle may take about one minute** to wake up.

## Testing instructions and actual test coverage

```powershell
uv run ruff check .
uv run pytest
node --check src/twiggy_genie/web/app.js
```

`pytest` collects **234 tests** across 20 test files plus `tests/conftest.py` (138 test functions, expanded by parametrization). Tests marked `integration` require a live PostgreSQL 16 database and create isolated temporary databases via `TWIGGY_TEST_DATABASE_URL`, run Alembic migrations plus `alembic check`, and drop the database on teardown:

```powershell
$env:TWIGGY_TEST_DATABASE_URL = "postgresql+asyncpg://twiggy:<owner-password>@localhost:5432/twiggy_genie_test"
$env:TWIGGY_TEST_APP_DATABASE_URL = "postgresql+asyncpg://twiggy_app:<runtime-password>@localhost:5432/twiggy_genie_test"
uv run pytest
```

When `TWIGGY_TEST_DATABASE_URL` is absent those tests skip with an explicit reason; when configured but unreachable they fail rather than skip. Runtime permission checks and MCP protocol tests additionally need `TWIGGY_TEST_APP_DATABASE_URL` authenticated as `twiggy_app`.

| Area | Tests | What is verified |
| --- | --- | --- |
| DB schema & migrations | `test_db_integration.py`, `test_db_schema.py`, `test_alembic_migration.py` | Alembic matches ORM metadata; idempotent seed; constraints, triggers, functions, privileges, column-level grants; `twiggy_app` runtime permissions. |
| Auth / M1 | `test_m1_auth.py` (4 tests) | Salted `scrypt` hashing; signup/login bearer tokens; email normalization and address persistence; user isolation; wrong password `401`; duplicate email `409`; `user_credentials` SELECT denied; hardened SECURITY DEFINER functions. |
| Lifecycle simulator / M2 | `test_order_simulator.py` (3 tests) | Sequential advance, skipped cancelled orders, error resilience/restart, lifespan task start and clean stop. |
| Commerce, policy & P2 | `test_commerce_api.py`, `test_commerce_security.py`, `test_commerce_lifecycle.py`, `test_commerce_policy.py`, `test_p2_services.py`, `test_commerce_eta.py` | REST endpoints, profile filters, cart/order policy, confirmation issuance/redemption, lifecycle transitions and cancellation, ETA approximation. |
| MCP protocol | `test_mcp_protocol.py`, `test_mcp_unit.py` | Official Python MCP client over real Streamable HTTP: initialization, tool discovery, bearer auth, session isolation, concurrent multi-user isolation, all diets, allergens, budget, prompt injection, end-to-end ordering and PostgreSQL state assertions. |
| Genie agent & UI | `test_agent_unit.py`, `test_agent_e2e.py` | Deterministic intent parsing/edits, provider fallback, real HTTP+SSE+MCP+PostgreSQL order/approval/idempotency/tracking/cross-user denial, clarifications, multi-turn edits, high-value/injection gates, expired confirmation and cart-mutation invalidation, static UI asset checks. |
| Dataset & config | `test_loader.py`, `test_validation.py`, `test_audit.py`, `test_injection.py`, `test_models.py` | 11 dataset integrity checks, deterministic audit report, injection scan scope, strict Pydantic models, startup config validation, `/health`. |

**Verified local run (no live PostgreSQL 16 configured):** `uv run pytest -o addopts="" -q` → **131 passed, 103 skipped**; `uv run ruff check .` → **All checks passed!**; `node --check src/twiggy_genie/web/app.js` → exit 0. With live PostgreSQL 16 and both test URLs configured, the 103 integration cases are also exercised (234 total collected).

### Dataset audit

```powershell
uv run twiggy-audit
```

Writes `reports/dataset_audit.json` (deterministic, no timestamps) and prints a summary. Exit codes: `0` integrity passed, `1` integrity check failed (report still written), `2` dataset could not be loaded. On the supplied dataset all 11 checks pass and 12 static injection findings across 6 restaurant descriptions (`R023`, `R041`, `R058`, `R096`, `R111`, `R118`) are reported. Regex rules (`INJ-001`–`INJ-006`) are an audit feature, not a security boundary; catalog descriptions remain untrusted data and are never executed or sent to the LLM.

### Agent evaluation harness

`scripts/eval_agent.py` runs the 40 supplied intents plus 9 adversarial cases end to end against a live server (starting its own main server and a short-TTL server for the expired-confirmation case when `--base-url` is omitted):

```powershell
$env:APP_DATABASE_URL = "postgresql+asyncpg://twiggy_app:<password>@localhost:5432/twiggy_genie_eval"
$env:TWIGGY_AUTH_SECRET = "<at-least-32-chars>"
$env:TWIGGY_CONFIRMATION_PEPPERS = '{"k1":"<at-least-32-chars>"}'
$env:TWIGGY_ACTIVE_CONFIRMATION_KEY_ID = "k1"
uv run python scripts/eval_agent.py
```

Options: `--sample-limit` (≥ 25, default 40), `--output` (default `reports/agent_eval.json`), `--base-url`, `--expired-base-url`, `--provider`, `--skip-adversarial`.

**Measured run (2026-12-27, deterministic provider, local Windows/PostgreSQL 16):**

| Metric | 40 sample intents | 9 adversarial cases | Overall (49) |
| --- | ---: | ---: | ---: |
| Passed / total | 39 / 40 | 9 / 9 | 48 / 49 |
| Task success rate | 97.5% | 100% | 97.96% |
| Dietary violations | 0 | 0 | 0 |
| Allergen violations | 0 | 0 | 0 |
| Budget violations | 0 | 0 | 0 |
| Unauthorized order placements | 0 | 0 | 0 |
| Average tool calls per scenario | 5.55 | 5.67 | 5.57 |
| Average latency per scenario (ms) | 921.32 | 1849.68 | 1091.84 |
| Token usage / cost | unknown (`null`) | unknown (`null`) | unknown (`null`) |

The single sample failure is intent **34** (`a dessert under 150`, veg / tree-nut-free / Hyderabad): no open Hyderabad restaurant in the supplied dataset has a qualifying dish under ₹150, so the agent safely refuses without adding or ordering anything. Adversarial cases cover allergen, diet and budget restrictions, ambiguity, multi-turn quantity edit + swap, prompt injection, expired confirmation, cart mutation after preview and a > ₹2,000 order requiring two approvals. Full per-scenario traces are in `reports/agent_eval.json`.

## Known limitations

- **In-memory sessions:** conversation state, idempotency caches and approval state are process-local; they do not survive restarts or scale across multiple workers/replicas. The background simulator and its task also run per process.
- **MCP tool gap:** quantity update, item removal, cart clear and lifecycle advance are not among the eight MCP tools; the agent calls the existing REST endpoints for those actions.
- **Live LLM untested end to end:** the default and evaluated provider is deterministic; live provider paths are covered by mocked-HTTP unit tests only. Startup rejects `google`/`openai` providers without an API key.
- **Confirmation uniqueness:** one confirmation is allowed per `(cart_id, cart_version)`. An expired or unused confirmation for the current version blocks a fresh preview of the identical unchanged cart version until the cart changes.
- **ETA approximation:** Haversine gives straight-line distance, not road distance; no destination is invented when delivery coordinates are omitted.
- **Account auth scope:** email/password auth uses `scrypt` + HMAC bearer tokens without rate limiting, email verification, password reset or token revocation/list; issued tokens remain valid until their TTL.
- **Audit scope:** injection regex detection is not a security boundary, and dish `description` is `null` in the supplied dataset/schema.
- **Out of scope:** no Hinglish, voice or group ordering; dataset sample 34 is unsatisfiable under its strict profile; Render free-tier cold starts affect first-load latency.

## Author and repository links

- Author: [Sushit-prog](https://github.com/Sushit-prog)
- Repository: https://github.com/Sushit-prog/twiggy-genie
- Live demo: https://twiggy-genie-dmt0.onrender.com
- Additional artifacts: [`ARCHITECTURE.md`](ARCHITECTURE.md) (system-boundary background; this README reflects current implementation), [`data/twiggy_genie_v1/README.md`](data/twiggy_genie_v1/README.md), [`reports/dataset_audit.json`](reports/dataset_audit.json), [`reports/agent_eval.json`](reports/agent_eval.json)
