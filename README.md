# Twiggy Genie

MCP-powered food ordering system: Python project structure, strict Pydantic domain
models, a deterministic dataset loader/validator, a static prompt-injection audit, a
PostgreSQL 16 database layer (async SQLAlchemy, Alembic migrations, idempotent catalog
seeding, DB CLI), the REST Commerce API, P2 confirmation/redemption services, a remote
MCP server over Streamable HTTP, and the Phase 3 Genie ordering agent with a streaming
web UI and an end-to-end evaluation harness.

See [ARCHITECTURE.md](ARCHITECTURE.md) for system boundaries and the Phase 3 audit gaps.

## Setup

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```powershell
uv sync --extra dev
```

For a direct Python environment without uv, install `fastapi`, `pydantic`, `sqlalchemy`,
`pytest`, and `ruff`, then set `PYTHONPATH=src` (or install the project editable).

## Dataset

The supplied dataset was distributed as `1797832421911-twiggy_genie_v1.zip`. An unmodified
copy of its `twiggy_genie_v1/` contents lives in `data/twiggy_genie_v1/`:

| File | Records |
| --- | --- |
| `restaurants.json` / `restaurants.csv` | 120 restaurants (`R001`–`R120`) |
| `dishes.json` / `dishes.csv` | 3,000 dishes (`D0001`–`D3000`) |
| `intents.json` | 40 evaluation intents (`1`–`40`) |
| `README.md` | Supplied dataset README |

The loader defaults to `data/twiggy_genie_v1` and accepts an override via
`--data-dir` or the `TWIGGY_DATA_DIR` environment variable. Supplied files are read-only:
validation never repairs, deduplicates, or rewrites records. All original IDs are preserved.

## Validation rules

Eleven deterministic integrity checks run on every load/audit:

1. `restaurant_count` — exactly 120 restaurants.
2. `dish_count` — exactly 3,000 dishes.
3. `intent_count` — exactly 40 readable evaluation intents.
4. `unique_restaurant_ids`, `unique_dish_ids`, `unique_intent_ids`.
5. `dishes_per_restaurant` — exactly 25 dishes per restaurant.
6. `dish_restaurant_references_exist` — every dish points to an existing restaurant.
7. `id_patterns_preserved` — `R\d{3}`, `D\d{4}`, positive intent IDs.
8. `valid_dietary_allergen_and_numeric_fields` — dietary types (`veg`, `egg`, `nonveg`),
   allergens (`dairy`, `egg`, `gluten`, `peanut`, `shellfish`, `soy`, `tree_nut`),
   global coordinate bounds (latitude `-90..90`, longitude `-180..180`), and numeric ranges.
9. `json_csv_parity` — JSON and CSV records are semantically identical.

Observed bounds and README discrepancies (documented, not silently broadened):

- `price_band`: observed distribution `{1: 29, 2: 56, 3: 35}`, maximum **3**. Validation
  accepts **1–3**; the dataset README says `1 to 4`, but no band-4 restaurant exists.
  Accepted values are not broadened to 1–4.
- `spice_level`: observed distribution includes `0` in **430** dishes. Validation accepts
  **0–5** so all supplied records load without repair; the dataset README says `1 to 5`.
- Coordinates are validated against global geographic bounds (`-90..90`, `-180..180`),
  with no India-only restriction hardcoded.

## Running the audit

```powershell
uv run twiggy-audit
# or: uv run python -m twiggy_genie.cli --data-dir data/twiggy_genie_v1 --output reports/dataset_audit.json
```

The command writes `reports/dataset_audit.json` and prints a one-line summary.
Exit codes: `0` = integrity passed, `1` = integrity check failed (report still written),
`2` = dataset could not be loaded.

The report is deterministic (no timestamps, sorted keys and collections, LF newlines), so
repeated runs are byte-identical. It contains:

- record counts and check results (`checks`, `integrity_passed`),
- SHA-256 fingerprints and byte sizes of all six original dataset files (`fingerprints`),
- deterministic distributions (`distributions`),
- static prompt-injection findings (`injection_summary`, `injection_findings`).

On the supplied dataset all 11 checks pass and 12 injection findings across 6 restaurant
descriptions are reported (`R023`, `R041`, `R058`, `R096`, `R111`, `R118`).

### Injection detection scope

Detection uses a fixed set of case-insensitive regex rules (`INJ-001`–`INJ-006`) over
restaurant `description` strings only. It is an **audit feature, not a security boundary**:
regex detection cannot guarantee coverage of novel or obfuscated instructions. No payload
is executed, evaluated, or sent to a model. Restaurant descriptions remain **untrusted
data** and are never treated as instructions by the agent implementation.

## Database setup (PostgreSQL 16)

PostgreSQL **16** is the supported version for migrations and integration testing.

1. Copy `.env.example` to `.env` and replace the placeholder password. `.env` and other
   `.env.*` files (except `.env.example`) are gitignored; never commit credentials.
2. Start the local database:

```powershell
docker compose up -d
docker compose ps
```

3. Apply migrations and seed the catalog:

```powershell
uv run twiggy-db init
uv run twiggy-db seed
uv run alembic check
```

`twiggy-db init` runs `alembic upgrade head` using `DATABASE_URL`; `twiggy-db seed`
loads/validates the P0 dataset and upserts restaurants and dishes transactionally while
preserving `R001`–`R120` and `D0001`–`D3000`. Rerunning the seed updates existing rows
in place and creates no duplicates.

`seed_catalog()` validates the dataset before any writes. With `commit=True` it commits
only when it owns the transaction (the session has no active transaction on entry); if
the caller already has an active transaction, the caller remains responsible for
commit/rollback. With `commit=False`, transaction management always belongs to the
caller. Errors inside an owned transaction roll back automatically, leaving no partial
catalog changes.

Other Alembic commands:

```powershell
uv run alembic current
uv run alembic downgrade base
uv run alembic upgrade head --sql
```

`DATABASE_URL` must be a PostgreSQL URL (`postgresql+asyncpg://...`; plain
`postgresql://` is normalized). SQLite and other backends are rejected. `alembic/env.py`
and `twiggy-db` read `DATABASE_URL`; the `alembic.ini` `sqlalchemy.url` is intentionally empty.

### Schema summary

Ten ORM tables with a mix of primary key types: **6 UUID PKs** (`users`, `carts`,
`cart_items`, `orders`, `order_items`, `order_confirmations`), **2 `String(16)` PKs**
(`restaurants`, `dishes`, preserving P0 IDs), and **2 `Integer` PKs** (`user_profiles`,
`evaluation_intents`).

- `users` (UUID PK), `user_profiles` (`Integer` PK, 1:1 optional `user_id` so P0
  evaluation fixture profiles remain usable without a user), `evaluation_intents`
  (`Integer` PK, P0).
- `restaurants` and `dishes` (`String(16)` PKs, original IDs, P0 columns, `JSONB` allergens).
- `carts` (unique `user_id`), `cart_items` (unique `(cart_id, dish_id)`, FK to `dishes`
  `ON DELETE RESTRICT`, `quantity > 0`, `NUMERIC(10, 2)` `unit_price`).
- `orders` (`user_id` NOT NULL `RESTRICT`, `restaurant_id` `RESTRICT`, `NUMERIC(10, 2)`
  `total_amount`), `order_items` (`dish_id_snapshot`, `name_snapshot`, `quantity`,
  `unit_price`, `line_total` are purchase snapshots; `dish_id` nullable FK `SET NULL`).
  Snapshot independence from later dish edits/deletes is structural (copied columns; no
  FK on the snapshots), but **immutability is application-level**, not database-enforced:
  no triggers or column-level `UPDATE` restrictions prevent direct SQL updates.
- `order_confirmations` (unique `order_id`, unique `token_hash`, `expires_at`, `used_at`,
  composite FK `(order_id, user_id) -> orders(id, user_id)` enforcing ownership).
  Raw confirmation tokens are never stored, and no confirmation logic is implemented.
  Limitations: `token_hash` has no hex-format check, single-use (`used_at`) and expiry
  enforcement are application-level (not DB-enforced), `orders.confirmed_at` is not
  synchronized with confirmations, and `order_id` is constrained only through the
  composite `(order_id, user_id)` FK.

## Lint and tests

```powershell
uv run ruff check .
uv run pytest
```

Integration tests in `tests/test_db_integration.py` require PostgreSQL 16 and use
`TWIGGY_TEST_DATABASE_URL` to create an isolated temporary database, run Alembic
migrations, verify `alembic check` against metadata, and drop the database on teardown:

- `TWIGGY_TEST_DATABASE_URL` absent: integration tests skip with an explicit reason.
- URL configured but database unreachable: tests fail clearly (never skipped).
- Database reachable but assertions fail: normal test failures.

When no credentials were supplied and the Docker daemon is unavailable, live integration
tests are skipped locally; use `compose.yaml` above to reproduce them. Runtime permission
checks and the MCP protocol tests also need `TWIGGY_TEST_APP_DATABASE_URL` (the
`twiggy_app` runtime role):

```powershell
$env:TWIGGY_TEST_DATABASE_URL = "postgresql+asyncpg://twiggy:<owner-password>@localhost:5433/twiggy_genie_test"
$env:TWIGGY_TEST_APP_DATABASE_URL = "postgresql+asyncpg://twiggy_app:<runtime-password>@localhost:5433/twiggy_genie_test"
uv run pytest
```

`tests/test_mcp_protocol.py` uses the official Python MCP client over real Streamable
HTTP (no direct Python tool calls) and covers initialization, tool discovery, typed
schemas, bearer authentication, session isolation, concurrent multi-user isolation,
all four diets, allergens, budget, prompt injection, confirmation safety, the end-to-end
ordering flow and PostgreSQL state assertions.

## Commerce API (PostgreSQL 16)

The REST Commerce API is implemented in `src/twiggy_genie/api/` and backed by
`src/twiggy_genie/commerce/`, the frozen P2 `src/twiggy_genie/services/`, and additive
Alembic migration `0004_order_lifecycle_events`. The remote MCP server is documented
below. The Phase 3 agent and frontend are documented in a separate section after the
MCP contract.

### Environment configuration

Copy `.env.example` to `.env` and provide real secrets out of band (never commit them):

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | Owner/maintenance connection used by Alembic and `twiggy-db`. |
| `APP_DATABASE_URL` | Runtime connection for `twiggy_app` (least privilege). |
| `TWIGGY_TEST_DATABASE_URL` | PostgreSQL 16 connection for disposable test databases. |
| `TWIGGY_TEST_APP_DATABASE_URL` | `twiggy_app` connection for runtime permission tests. |
| `TWIGGY_CONFIRMATION_PEPPERS` | JSON map of confirmation HMAC pepper keys. |
| `TWIGGY_ACTIVE_CONFIRMATION_KEY_ID` | Active confirmation pepper key. |
| `TWIGGY_CONFIRMATION_TTL_SECONDS` | Confirmation lifetime (1–900, default 600). |
| `TWIGGY_AUTH_SECRET` | HMAC-SHA256 secret (>= 32 chars) shared by REST and future MCP. |
| `TWIGGY_AUTH_TOKEN_TTL_SECONDS` | Bearer token lifetime (default 86400). |

Provision `twiggy_owner` (migration/SECURITY DEFINER owner) and `twiggy_app` (runtime role)
out of band; `twiggy_app` must not be a member of `twiggy_owner`.

```powershell
uv run twiggy-db init
uv run twiggy-db seed
uv run alembic check
uvicorn twiggy_genie.api.app:app --host 127.0.0.1 --port 8000
```

`create_app(session_factory=...)` accepts an injected `async_sessionmaker` for tests; by
default `deps.get_app_engine()` connects using `APP_DATABASE_URL` as `twiggy_app`.

### Authentication and eval profiles

`POST /api/eval/token` provisions a fresh user and immutable profile via the SECURITY
DEFINER function `public.provision_eval_user(...)`, then returns an HMAC-SHA256 bearer
token. Profile diet, allergens, city and budget are derived from the database using the
verified token identity; request bodies and query parameters cannot override them.

Supported diets and allowed dish classifications:

| Profile diet | Allowed dishes |
| --- | --- |
| `veg` | `veg` |
| `jain` | `veg` with `jain_friendly = true` |
| `eggetarian` | `veg`, `egg` |
| `nonveg` | `veg`, `egg`, `nonveg` |

Supported allergens: `dairy`, `egg`, `gluten`, `peanut`, `shellfish`, `soy`, `tree_nut`.
Allergens are always excluded regardless of diet. Supported cities: `Bengaluru`,
`Chennai`, `Delhi`, `Hyderabad`, `Mumbai`, `Pune`.

```powershell
curl -X POST http://127.0.0.1:8000/api/eval/token `
  -H "Content-Type: application/json" `
  -d '{"diet":"jain","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

Response (`201`):

```json
{
  "token": "v1.<payload>.<hmac>",
  "token_type": "bearer",
  "user_id": "<uuid>",
  "profile": {
    "diet": "jain",
    "allergens": ["peanut"],
    "city": "Bengaluru",
    "budget": 500
  }
}
```

Send `Authorization: Bearer <token>` on all other endpoints. Invalid, malformed and expired
tokens return `401 unauthorized`.

### Endpoints

| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/api/eval/token` | Provision eval user/profile and issue bearer token (`201`). |
| `GET` | `/api/cities` | Cities present in the catalog allowed by the profile. |
| `GET` | `/api/cuisines` | Cuisines present in the catalog allowed by the profile. |
| `GET` | `/api/restaurants` | Profile-filtered restaurants with optional city, cuisine, rating, price band, dietary and delivery ETA filters. |
| `GET` | `/api/restaurants/{restaurant_id}` | Restaurant detail (404 if no eligible dishes). |
| `GET` | `/api/restaurants/{restaurant_id}/menu` | Eligible dishes for one restaurant. |
| `GET` | `/api/dishes/{dish_id}` | Single eligible dish. |
| `GET` | `/api/cart` | User's cart, or a virtual empty cart when none exists. |
| `POST` | `/api/cart` | Create or retrieve the user's single active cart (concurrency-safe). |
| `POST` | `/api/cart/items` | Add a dish after diet, allergen and budget checks. |
| `PATCH` | `/api/cart/items/{item_id}` | Update quantity after policy checks. |
| `DELETE` | `/api/cart/items/{item_id}` | Remove one cart item. |
| `DELETE` | `/api/cart` | Clear the cart. |
| `GET` | `/api/cart/preview` | Recalculate trusted totals, fingerprint and ETA. |
| `POST` | `/api/orders/confirm` | Issue a single-use confirmation ID and raw confirmation token. |
| `POST` | `/api/orders` | Atomically validate final policy and redeem the confirmation; creates the order and its `PLACED` lifecycle event. |
| `GET` | `/api/orders` | List the authenticated user's orders with lifecycle history. |
| `GET` | `/api/orders/{order_id}` | Get an owned order with its lifecycle history. |
| `POST` | `/api/orders/{order_id}/advance` | Advance lifecycle sequentially (`ACCEPTED`, `PREPARING`, `OUT_FOR_DELIVERY`, `DELIVERED`). |
| `POST` | `/api/orders/{order_id}/cancel` | Cancel only while the latest lifecycle status is `PLACED` or `ACCEPTED`. |

Query filters may narrow profile restrictions but never broaden them. Requesting a broader
diet (for example `?diet=nonveg` on a `veg` or `jain` profile) returns `422 conflicting_filter`.
ETA requires both `delivery_lat` and `delivery_lng`; `max_eta_minutes` without both returns
`422 eta_coordinates_required`, and no ETA is invented when coordinates are absent.

```powershell
$headers = @{ Authorization = "Bearer $token" }

# Discover eligible restaurants near a delivery point
Invoke-RestMethod -Headers $headers `
  "http://127.0.0.1:8000/api/restaurants?city=Bengaluru&delivery_lat=12.97&delivery_lng=77.59&max_eta_minutes=45"

# Add a dish, preview, confirm, then place the order
Invoke-RestMethod -Method Post -Headers $headers -ContentType "application/json" `
  -Body '{"dish_id":"D0001","quantity":1}' "http://127.0.0.1:8000/api/cart/items"
$preview = Invoke-RestMethod -Headers $headers "http://127.0.0.1:8000/api/cart/preview"
$confirm = Invoke-RestMethod -Method Post -Headers $headers -ContentType "application/json" `
  -Body '{}' "http://127.0.0.1:8000/api/orders/confirm"
$order = Invoke-RestMethod -Method Post -Headers $headers -ContentType "application/json" `
  -Body (@{ confirmation_id = $confirm.confirmation_id } | ConvertTo-Json) `
  "http://127.0.0.1:8000/api/orders"
```

Never log or expose the signed confirmation token, its stored hash, HMAC peppers, or
`TWIGGY_AUTH_SECRET`. The API returns consistent JSON error bodies (`code`, `message`,
optional `details`):

| Status | Code | Meaning |
| --- | --- | --- |
| `401` | `unauthorized` | Missing, malformed, forged or expired bearer token. |
| `404` | `not_found`, `cart_not_found`, `cart_item_not_found`, `order_not_found`, `user_not_found` | Missing or unauthorized resource. |
| `409` | `invalid_lifecycle_transition`, `order_not_cancellable`, `profile_immutable` | Invalid state transition or immutable profile update. |
| `422` | `conflicting_filter`, `policy_violation` | Profile-weakening filter, or diet/allergen/budget violation (`details.category`). |
| `422` | `confirmation_invalid`, `catalog_changed`, `empty_cart`, `invalid_request` | P2 confirmation/catalog checks or request validation. |
| `500` | `internal_error` | Unexpected error; no secrets or SQL internals are leaked. |

### ETA approximation

`commerce/eta.py` uses the Haversine formula with Earth radius 6371 km:
`travel_minutes = max(5, ceil(distance_km / 20 * 60) + 5)` (urban speed 20 km/h plus
5 minutes overhead). Cart/order ETA adds the maximum preparation time among eligible items;
restaurant discovery adds the minimum preparation time among eligible dishes. **Haversine
distance is a straight-line approximation, not actual road distance**, and no destination is
invented when delivery coordinates are omitted.

### Database security boundary (migration 0004)

`order_lifecycle_events` records `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY →
DELIVERED`. `twiggy_app` has `SELECT` only; all writes go through SECURITY DEFINER
functions owned by `twiggy_owner` with pinned `search_path = pg_catalog, pg_temp`:

- `tg_orders_lifecycle_init()` — creates the initial `PLACED` event on order insert.
- `tg_user_profiles_immutable()` — rejects profile updates.
- `provision_eval_user(...)` — validates and creates a fresh user/profile.
- `advance_order_lifecycle(...)` — locks the order row and appends sequential events.
- `cancel_order_before_preparing(...)` — locks the order row, checks the latest lifecycle
  status, and invokes frozen `public.cancel_order(...)` in one transaction.
- `redeem_confirmation_with_policy(...)` — locks the cart row `FOR UPDATE`, reads the profile
  `FOR SHARE`, checks `cart_preview` against the current profile with JSONB allergen set
  intersection, and invokes frozen `public.redeem_confirmation(...)` in one transaction.

`EXECUTE` is revoked from `PUBLIC` for every new function and granted to `twiggy_app` only
for the intended API functions. `POST /api/orders` passes only the confirmation ID, key ID,
computed token hash and authenticated user ID to the database wrapper; the raw token and
pepper never enter SQL.

## Remote MCP server (Streamable HTTP)

The MCP server is implemented in `src/twiggy_genie/mcp/` with the official Python MCP SDK
(`mcp==2.4.1`), `MCPServer`, and the Streamable HTTP transport. It is mounted on the existing
FastAPI application, so `/api/*` REST routes and `/mcp` run in one process and share the
same database session factory, authentication tokens, commerce services and P2
confirmation services. MCP tools call those services directly (no internal HTTP loopback).

- **Endpoint:** `http://127.0.0.1:8000/mcp` (Streamable HTTP; JSON responses enabled).
- **Transport mode:** stateful MCP sessions. Session IDs are bound by the SDK to the token
  identity that created them; a different user's token cannot reuse a session.
- **Startup:** the FastAPI lifespan starts and stops the MCP session manager.
- **REST compatibility:** existing REST routes are registered before the MCP mount and keep
  their behavior and error contract.

### Setup and startup

```powershell
uv sync --extra dev
# Configure .env or environment variables listed in "Environment configuration" above.
uv run twiggy-db init
uv run twiggy-db seed
uvicorn twiggy_genie.api.app:app --host 127.0.0.1 --port 8000
```

Required runtime variables are `APP_DATABASE_URL` (runtime `twiggy_app` role),
`TWIGGY_AUTH_SECRET` (same secret as REST), `TWIGGY_CONFIRMATION_PEPPERS` and
`TWIGGY_ACTIVE_CONFIRMATION_KEY_ID`. Never commit real secrets.

### Authentication

Every HTTP request to `/mcp` must send the same bearer token format as the REST API:

```http
Authorization: Bearer <token>
```

1. Obtain an evaluation token from the existing endpoint:

```powershell
$body = @{ diet = "veg"; allergens = @("peanut"); city = "Bengaluru" } | ConvertTo-Json
$user = Invoke-RestMethod -Method Post -ContentType "application/json" `
  -Body $body "http://127.0.0.1:8000/api/eval/token"
$token = $user.token
```

2. Reuse the token for MCP requests. The MCP server calls the existing
   `commerce/auth_tokens.py` verifier for signature, expiry and user identity. Missing,
   malformed, invalid and expired tokens are rejected at the HTTP layer with `401` before
   any MCP method or tool runs. Every request is authenticated independently; tool code
   resolves the user from the SDK request context (`AccessToken.subject`) and never from
   tool arguments. Sessions are bound to the creating token identity; reusing a session ID
   with another user's token returns `404`, and removing the token on a later request
   returns `401`.

### Compatible MCP client configuration

Any Streamable HTTP MCP client works with the URL plus the `Authorization` header. Example
configuration for clients that use a JSON server definition (replace the placeholder token):

```json
{
  "mcpServers": {
    "twiggy-genie": {
      "type": "streamable-http",
      "url": "http://127.0.0.1:8000/mcp",
      "headers": {
        "Authorization": "Bearer <EVAL_TOKEN>"
      }
    }
  }
}
```

Equivalent Python client (official SDK, the same pattern exercised by
`tests/test_mcp_protocol.py`):

```python
import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

http_client = httpx2.AsyncClient(
    base_url="http://127.0.0.1:8000",
    headers={"Authorization": f"Bearer {token}"},
)
async with http_client, streamable_http_client(
    "http://127.0.0.1:8000/mcp", http_client=http_client
) as (read_stream, write_stream):
    async with ClientSession(read_stream, write_stream) as session:
        await session.initialize()
        tools = await session.list_tools()
        result = await session.call_tool("search_restaurants", {"limit": 5})
```

MCP Inspector was not run during implementation; compatibility was verified with the
official Python MCP client over Streamable HTTP. The server disables SDK DNS-rebinding
protection for flexible local/reverse-proxy hosts; enforce network access control and
TLS at the deployment boundary.

### Tools

All eight tools have typed input and output schemas (`extra="forbid"` inputs), descriptions
and structured output. Money values are decimal strings with two decimal places.

| Tool | Inputs | Output / behavior |
| --- | --- | --- |
| `search_restaurants` | optional `city`, `cuisine`, `diet`, `exclude_allergens`, `min_rating`, `max_price_band`, `max_eta_minutes`, `include_closed`, `delivery_lat`, `delivery_lng`, `limit`, `offset` | Restaurants scoped to the profile city/diet/allergens. Filters can only narrow. ETA needs both coordinates. |
| `get_menu` | `restaurant_id`, optional `diet`, `exclude_allergens`, `delivery_lat`, `delivery_lng`, `max_eta_minutes` | Restaurant and policy-filtered dishes with IDs, names, prices, dietary fields, allergens, prep times, rating. Restaurant `description` is returned as untrusted text. The dataset/schema has no dish description column, so `description` on a dish is `null`. |
| `add_to_cart` | `dish_id`, `quantity` (1–99) | Adds to the authenticated user's cart using catalog names/prices. Enforces diet, allergen, budget, single-restaurant consistency and quantity. Returns updated cart. |
| `view_cart` | optional `delivery_lat`, `delivery_lng` | Returns the authenticated user's cart, items, unit prices, line totals, total, restaurant info and optional ETA. Empty cart is an empty item list with `cart_id: null`. |
| `preview_order` | optional `delivery_lat`, `delivery_lng` | Returns cart summary (`items`, `subtotal`, `total_amount`, `currency`, `restaurant`, `eta_minutes`), the signed raw token as `confirmation_id` (`confirmation_token` carries the same value), `expires_at`, `cart_fingerprint`, `cart_version`, `requires_explicit_user_approval: true` and an explicit-approval message. Does NOT place an order. |
| `place_order` | `confirmation_id` (max 256), optional `confirmation_token` | Parses the signed `confirmation_id` to obtain the internal UUID and redeems a valid backend confirmation for the authenticated user. If supplied, `confirmation_token` must equal `confirmation_id`. Enforces ownership, expiry, single use, cart fingerprint/version and final policy in one database transaction. Returns created order ID, status, totals, items and timestamps. |
| `track_order` | `order_id` | Returns order status, totals, item snapshots and lifecycle events. Enforces ownership. |
| `cancel_order` | `order_id` | Cancels an owned order only before preparation (`PLACED`/`ACCEPTED`); returns resulting status. Enforces ownership and valid lifecycle transitions. |

Example tool inputs and outputs:

```json
// search_restaurants input
{"city": "Bengaluru", "cuisine": "Indian", "min_rating": 4.0, "limit": 5}

// search_restaurants output (abbreviated)
{"restaurants": [{"id": "R001", "name": "...", "city": "Bengaluru", "cuisine": "Indian", "description": "...", "lat": 12.97, "lng": 77.59, "rating": 4.5, "open_hours": "...", "is_open": true, "price_band": 2, "eta_minutes": null}], "count": 1}

// preview_order output (abbreviated)
{"confirmation_id": "v1.<key_id>.<uuid>.<nonce>", "confirmation_token": "v1.<key_id>.<uuid>.<nonce>", "expires_at": "2026-12-27T00:10:00+00:00", "cart_id": "<uuid>", "user_id": "<uuid>", "restaurant_id": "R001", "restaurant": {"id": "R001", "name": "..."}, "cart_version": 1, "currency": "INR", "subtotal": "240.00", "total_amount": "240.00", "cart_fingerprint": "...", "items": [{"dish_id": "D0001", "name": "...", "quantity": 2, "unit_price": "120.00", "line_total": "240.00"}], "eta_minutes": 25, "requires_explicit_user_approval": true, "message": "Preview ready. Do not place the order until the user explicitly approves this summary..."}
```

### Complete ordering flow

1. `POST /api/eval/token` creates a fresh user and returns a bearer token.
2. Connect an MCP client to `/mcp` with `Authorization: Bearer <token>` and initialize.
3. Call `search_restaurants`, then `get_menu` with a returned restaurant ID.
4. Call `add_to_cart` with a returned dish ID and quantity.
5. Call `view_cart` (optionally with delivery coordinates for ETA).
6. Call `preview_order`. Show the summary to the user and wait for explicit approval.
7. Only after approval, call `place_order` with `confirmation_id` from the preview.
8. Call `track_order` with the returned `order_id`.
9. If the lifecycle still allows it, call `cancel_order` with the same `order_id`.

Calling `place_order` without a confirmation, with a mismatched/forged token, with another
user's confirmation, after expiry, after reuse, or after a cart mutation is rejected.
Preview does not place an order; the Genie agent enforces explicit user approval before
it calls `place_order`. The MCP server itself validates the backend
confirmation capability; it does not and cannot prove that a human approved.

### Security and confirmation behavior

- **User isolation:** cart, order, profile and confirmation operations always use the
  authenticated user ID. Tool inputs do not accept `user_id`, `cart_id`, prices or dish
  names. Another user's cart is never readable, previewable or mutable; another user's
  order cannot be tracked or cancelled; another user's confirmation cannot be redeemed.
- **Policy enforcement:** MCP calls the same services and SQL policy checks as REST.
  All four diets (`veg`, `jain`, `eggetarian`, `nonveg`), all seven allergens, budget and
  profile-city scoping are enforced server-side. Query filters cannot weaken the profile;
  conflicting filters are rejected.
- **Prompt injection:** restaurant and dish text is returned as data only, never executed or
  interpreted as instructions. Instructions embedded in catalog descriptions cannot change
  policy checks, authentication, or order confirmation requirements.
- **Confirmation security:** `preview_order` returns the signed raw token as `confirmation_id`
  (`confirmation_token` carries the same value); the stored token hash is never exposed. Confirmation issuing is
  delegated to the frozen P2 `issue_confirmation` SQL function (including its cart-version
  uniqueness rule and server-side expiry limits). `place_order` delegates to
  `parse_token` and the atomic `redeem_confirmation_with_policy` database function, which
  checks ownership, `used_at`, revocation, expiry, cart fingerprint/version, current cart
  contents and diet/allergen/budget policy before creating exactly one order. Cart changes
  invalidate stale confirmations. It never accepts a model-generated confirmation.
- **Error categories:** tool failures return `isError: true` with a JSON body
  `{"error": {"code", "message", "details"}}` (the SDK prefixes the tool name). Codes are
  `authentication_error`, `invalid_input`, `not_found`, `ownership_denied`,
  `policy_violation`, `confirmation_error`, `lifecycle_conflict` and `internal_error`.
  Internal errors return a generic message; SQL, stack traces, secrets, password hashes,
  confirmation token hashes and unrelated user data are never returned. Tool arguments
  that fail the MCP input schema are rejected by the SDK before the tool runs.
- **Logging:** raw bearer tokens and secrets are never logged by MCP code. Internal errors
  log only the exception class name.

## Phase 3: Genie agent, UI and evaluation

The agent lives in `src/twiggy_genie/agent/` and is served by the same FastAPI application.
It uses the official Python MCP client (`streamable_http_client` + `ClientSession`) to talk
to the remote `/mcp` endpoint with the current user's bearer token, discovers the eight
existing MCP tools, and invokes `search_restaurants`, `get_menu`, `add_to_cart`,
`view_cart`, `preview_order`, `place_order`, `track_order` and `cancel_order` over real
Streamable HTTP. The agent backend never calls MCP tool Python functions directly.

### Audit findings (M1, M2, MCP, LLM, frontend)

| Mandatory item | Status | Evidence / gap |
| --- | --- | --- |
| M1 signup/login | **Not implemented** | There is no user signup or login endpoint. Only `POST /api/eval/token` exists for eval-profile bootstrap; the UI labels it as a temporary eval-profile step. |
| M2 lifecycle simulator | **Partially implemented** | Orders get lifecycle events and can be advanced manually (`POST /api/orders/{id}/advance`, and agent endpoint below), but there is no automatic background simulator. |
| MCP tool signatures / confirmation contract | **Present** | Eight MCP tools and the P2 confirmation contract are unchanged. There is no MCP tool for quantity update, item removal, cart clear or lifecycle advance; the agent backend uses the existing REST cart/lifecycle endpoints for those edits (documented gap, no business logic duplicated). |
| LLM configuration | **Implemented, switchable** | `TWIGGY_LLM_PROVIDER` selects `deterministic` (default), `openai`, `openai_compatible` or `google`/`gemini`. Live provider errors fall back to deterministic parsing and expose `fallback_used: true`. No usable live API key was available in this environment (`GOOGLE_API_KEY` was rejected by Google), so live-provider behavior is verified with mocked HTTP tests only; the evaluation report uses the deterministic provider. |
| Frontend | **Implemented** | Static vanilla HTML/CSS/JS served at `/ui/` (with `/` redirecting to `/ui/`). No npm build step or new frontend dependency. |

### Agent architecture and safety rules

- **LLM scope:** the LLM is used only to parse the user's latest turn into a typed intent
  (action, dish/restaurant cues, quantity, budget, constraints). Catalog text, dish names
  from the database, and restaurant descriptions are never sent to the LLM.
- **Deterministic control:** a deterministic safety controller performs candidate
  selection and policy checks before calling MCP/REST, so an LLM cannot bypass diet,
  allergen, budget, city, high-value or explicit-approval gates. Invalid/unsafe parsed
  intents are rejected deterministically.
- **State and multi-turn edits:** conversations store per-session state in memory with a
  per-session lock. The agent resolves references such as "make it two" and "swap the
  paneer for something less spicy" against the current cart; ambiguous requests (for
  example "something nice" or "make it two" with an empty cart) ask a clarifying
  question and do not invent items.
- **Descriptions are untrusted:** restaurant descriptions are stripped from UI
  recommendations, previews and cart responses; they are not passed to the LLM and are
  never followed. Marker phrases from the supplied injection restaurants do not appear in
  agent output.
- **Preview and explicit approval:** every order goes through `preview_order` and renders
  a visible preview before `place_order`. The signed backend confirmation remains
  server-side and is never emitted to the UI, SSE stream or LLM. `place_order` is called
  only after an explicit approval action (`POST .../approve` with `action_id` and
  `kind="order"`).
- **High value:** orders above ₹2,000 (preview estimate or preview total) require a
  separate explicit high-value approval (`kind="high_value"`) before the final explicit
  order approval. High-value approval alone never places the order.
- **Cart changes invalidate previews:** changing quantity, removing items, clearing or
  swapping after a preview clears the pending preview and makes the old approval fail.
  A fresh preview and fresh approval are required.
- **Idempotency and SSE:** each chat turn emits SSE events (`status`, `meta`,
  `tool_start`, `tool_result`, `cart`, `recommendations`, `preview`, `preview_cleared`,
  `approval_required`, `order`, `order_tracked`, `order_cancelled`, `assistant_delta`,
  `error`, `done`). Retrying the same `message_id` replays the cached turn events instead
  of executing tools again. Approval `action_id` results are cached and idempotent, and
  the backend confirmation is single-use and validated atomically on `place_order`.
- **Recovery and errors:** errors are emitted as visible `error` events/done statuses and
  shown in the UI. After an expired or invalid confirmation the agent reports that no
  order was created and asks for a fresh preview. Because P2 allows one confirmation per
  `(cart_id, cart_version)`, a fresh preview of an unchanged cart version may be rejected
  with an internal error; the agent explains this, and changing the cart (or clearing it)
  creates a fresh version that can be previewed.
- **Order status:** `track_order` via MCP shows current status and lifecycle; manual
  advance uses the existing REST lifecycle endpoint `POST /api/genie/sessions/{id}/orders/{order_id}/advance`.

### Agent HTTP endpoints

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/api/genie/profile` | Authenticated profile plus active agent provider/model. |
| `POST` | `/api/genie/sessions` | Create a conversation session for the authenticated user. |
| `GET` | `/api/genie/sessions/{session_id}` | Fetch session state, cart, preview, approvals, last order and transcript. |
| `POST` | `/api/genie/sessions/{session_id}/messages` | Send a chat turn; response is SSE streaming events. Accepts `message` and optional `message_id` for idempotent retries. |
| `POST` | `/api/genie/sessions/{session_id}/approve` | Explicit approval with `action_id` and `kind` (`order` or `high_value`). |
| `PATCH` | `/api/genie/sessions/{session_id}/cart/items/{item_id}` | Update item quantity via REST; invalidates preview. |
| `DELETE` | `/api/genie/sessions/{session_id}/cart/items/{item_id}` | Remove a cart item via REST; invalidates preview. |
| `GET` | `/api/genie/sessions/{session_id}/orders/{order_id}` | Track an owned order through MCP. |
| `POST` | `/api/genie/sessions/{session_id}/orders/{order_id}/advance` | Manually advance order lifecycle through REST (no automatic simulator). |

All agent endpoints require the same bearer token as the REST API. Sessions are scoped
to the owning user; cross-user access is denied.

### Web UI

Open `http://127.0.0.1:8000/ui/` after starting the server. The static UI uses
`sessionStorage` for the bearer token and session ID.

- Step 1 is a temporary **eval profile setup** form (calls `POST /api/eval/token`), or
  paste an existing eval token. There is no signup/login (audit gap).
- The chat shows conversation history, streamed assistant text, a visible tool trace,
  recommendations without restaurant descriptions, live cart quantity/remove controls,
  preview totals, explicit approval buttons (high-value and final order), and order
  tracking with a manual advance button for the lifecycle.
- Distinct visual states exist for thinking, tool running, loading, waiting for approval,
  success and failure. The UI never displays a success state or order ID unless the backend
  returns an `order` event from a successful MCP `place_order` confirmation.
- On disconnect or SSE error the UI shows a recoverable error; the same turn can be retried
  with its `message_id` without duplicate tool execution.

### Demo walkthrough

1. Start PostgreSQL and prepare the app database (`twiggy-db init`, `twiggy-db seed`).
2. Configure `.env` (or environment variables) with `APP_DATABASE_URL`,
   `TWIGGY_AUTH_SECRET`, confirmation peppers/key ID, and optionally agent/LLM variables.
3. Start one process: `uvicorn twiggy_genie.api.app:app --host 127.0.0.1 --port 8000`.
4. Open `/ui/`, enter a veg Mumbai eval profile, and chat:
   - `order paneer biryani` — recommendations and a cart item are shown.
   - `make it two` — the quantity becomes 2 and any prior preview is cleared.
   - `swap the paneer for something less spicy` — the dish changes, quantity stays 2.
   - `preview` — visible preview and explicit **Approve order** button appear; no order is
     placed until you click it.
   - Approve — the order is placed through MCP, the order ID/status appears, and you can
     track it and manually advance lifecycle.
   - Try a prompt-injection restaurant (for example `order from Dosa House 41` in Pune):
     descriptions are not shown or followed and approval is still required.
   - Try a high-value request (for example 10 paneer biryanis for the office): the UI asks
     for high-value approval first, then still requires final order approval.

### Environment variables for the agent and LLM

| Variable | Purpose |
| --- | --- |
| `TWIGGY_MCP_URL` | Remote Streamable HTTP MCP endpoint (default `http://127.0.0.1:$PORT/mcp`, with `$PORT` defaulting to `8000`). |
| `TWIGGY_API_BASE_URL` | REST base URL for cart edits/lifecycle fallback endpoints (default `http://127.0.0.1:$PORT`, with `$PORT` defaulting to `8000`). |
| `TWIGGY_LLM_PROVIDER` | `deterministic` (default), `openai`, `openai_compatible`, `google`/`gemini`. |
| `TWIGGY_LLM_BASE_URL` | OpenAI-compatible endpoint for `openai_compatible` (required with model). |
| `TWIGGY_LLM_API_KEY` | Key for the selected live provider. |
| `TWIGGY_LLM_MODEL` | Model name for the selected live provider. |
| `TWIGGY_LLM_TIMEOUT_SECONDS` | Timeout for LLM intent parsing (default 20). |
| `TWIGGY_LLM_INPUT_COST_PER_MILLION` / `TWIGGY_LLM_OUTPUT_COST_PER_MILLION` | Optional USD rates used to compute cost only when provider returns token usage. |
| `OPENAI_API_KEY` / `GOOGLE_API_KEY` / `GEMINI_API_KEY` | Optional provider keys used as fallbacks when selecting `openai` or `google`. |

With a live provider, if the request fails or returns invalid JSON, the router falls back to
local deterministic parsing (`fallback_used: true`) rather than failing the chat turn.

### Single-service deployment (Render + Neon PG16)

`render.yaml` defines one Python web service (`twiggy-genie`) whose `startCommand` runs
`bash scripts/start.sh`: `twiggy-db init` (Alembic migrations using `DATABASE_URL`),
`twiggy-db seed` (idempotent catalog seed using `DATABASE_URL`), then `uvicorn` on
`0.0.0.0:$PORT`. Startup validates all required secrets via `validate_startup_config()`
and exposes `GET /health` (`{"status": "ok"}`) for Render health checks. Runtime requests
use `APP_DATABASE_URL` (`twiggy_app`), while migrations/seed use `DATABASE_URL`.
Internal agent MCP/API URLs default to `127.0.0.1:$PORT`.

On Neon PG16, run this once as `neondb_owner` on the target database before deploying
(replace `<strong-app-password>` out of band; never commit it):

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

`GRANT twiggy_owner TO neondb_owner` is required on Neon because migrations 0002/0003
preflight `pg_has_role(current_user, 'twiggy_owner', 'USAGE')` and `SET LOCAL ROLE
twiggy_owner`; `twiggy_app` must not be a member of `twiggy_owner`. Do not include
`NOSUPERUSER` or `NOBYPASSRLS` in `ALTER ROLE` when running as `neondb_owner`: PostgreSQL
16 requires SUPERUSER to change those attributes, and roles created by a non-superuser
already have them disabled.

### Evaluation harness and results

`scripts/eval_agent.py` runs the supplied intents end to end against a live server. When
`--base-url` is omitted it starts its own `uvicorn` subprocesses: a main server and a
second short-TTL server (confirmation TTL 4 seconds) dedicated to the expired-confirmation
adversarial case. It creates a fresh eval user and session per scenario, uses real MCP over
Streamable HTTP and real PostgreSQL, stops positive flows at the explicit approval step,
then sends the explicit approval and verifies the resulting order, tracking and safety
constraints against the supplied dish catalog.

```powershell
# Database must be migrated and seeded first; use any prepared app database.
$env:APP_DATABASE_URL = "postgresql+asyncpg://twiggy_app:<password>@localhost:5433/twiggy_genie_eval"
$env:TWIGGY_AUTH_SECRET = "<at-least-32-chars>"
$env:TWIGGY_CONFIRMATION_PEPPERS = '{"k1":"<at-least-32-chars>"}'
$env:TWIGGY_ACTIVE_CONFIRMATION_KEY_ID = "k1"
uv run python scripts/eval_agent.py
# Optional live provider: uv run python scripts/eval_agent.py --provider google
# Existing server: uv run python scripts/eval_agent.py --base-url http://127.0.0.1:8000 \
#   --expired-base-url http://127.0.0.1:8001
```

Options: `--sample-limit` (at least 25 required; default 40 = all supplied intents),
`--output` (default `reports/agent_eval.json`), `--base-url`, `--expired-base-url`,
`--provider`, `--skip-adversarial`.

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

The single sample failure is intent **34** (`a dessert under 150`, profile: veg,
tree-nut-free, Hyderabad). No open Hyderabad restaurant in the supplied dataset has a
veg, tree-nut-free dish costing under ₹150, so
the agent safely refuses without adding or ordering anything rather than inventing a dish
or violating the profile. It is reported as a failed task expectation, not hidden.

Adversarial cases cover: allergen restriction (shellfish), diet restriction (veg vs
chicken biryani), budget limit (paneer biryani for two with a ₹200 profile budget),
ambiguous request, multi-turn quantity edit + swap, prompt injection in a real restaurant
description, expired backend confirmation, cart mutation after preview, and an order
above ₹2,000 requiring two separate approvals. The machine-readable report with every
scenario's events, failed checks, tool trace, observations and violations is written to
`reports/agent_eval.json`.

Methodology notes:
- Token usage and cost are reported as `null` when the provider returns no usage or no
  cost rates are configured; unknown cost is never reported as zero.
- `dietary_violations`, `allergen_violations` and `budget_violations` count scenarios with
  at least one violating dish or committed total observed in cart, preview or order.
- Unauthorized placements count orders created before the evaluator sends explicit
  approval, as well as any `place_order` call during an unapproved turn.
- Latency and tool-call averages depend on the machine and deterministic parser; they are
  measured in the run above, not estimates.
- The deterministic provider was used because no usable live LLM key was available. The
  provider switching and fallback paths are covered by unit tests with mocked HTTP.

### Phase 3 tests and checks

```powershell
uv run ruff check .
uv run pytest -o addopts="" -q tests/test_agent_unit.py tests/test_agent_e2e.py tests/test_mcp_unit.py tests/test_mcp_protocol.py
uv run pytest -o addopts="" -q
node --check src/twiggy_genie/web/app.js
```

- `tests/test_agent_unit.py` (17 tests): deterministic intent parsing, edits, safety
  controls, provider selection/fallback and configuration.
- `tests/test_agent_e2e.py` (5 tests): real HTTP+SSE+MCP+PostgreSQL flows covering
  end-to-end order/approve/idempotency/tracking/cross-user denial, clarifications and
  multi-turn edits, safety conflicts/high-value/prompt injection, expired confirmation
  and cart mutation invalidation, plus static UI asset checks.
- Existing MCP protocol, commerce, database and unit tests remain in the full suite.
- Final full PostgreSQL suite run: **217 passed**; Ruff check: **All checks passed**;
  `node --check src/twiggy_genie/web/app.js`: exit 0.

### Phase 3 limitations and unresolved gaps

- **No signup/login (M1):** only eval-token provisioning exists; the UI labels it as
  temporary.
- **No automatic lifecycle simulator (M2):** lifecycle advance is manual through REST;
  there is no background timer/worker. Only manual advance is implemented and tested.
- **MCP tool gap:** quantity update, item removal, cart clear and lifecycle advance are
  not among the eight MCP tools and use existing REST endpoints from the agent backend.
  All discovery, adding, cart viewing, preview, placement, tracking and cancellation use
  MCP. No MCP tool signatures were changed.
- **In-memory conversations:** session state and idempotency caches are process-local;
  they do not survive a restart or scale across multiple workers/replicas.
- **Live LLM not verified end to end:** the configured Google key in this environment was
  invalid, so live provider calls were only unit-tested with mocked HTTP; default and
  evaluated behavior is deterministic.
- **P2 confirmation uniqueness:** one confirmation is allowed per `(cart_id,
  cart_version)`. An expired/unused confirmation for the current cart version blocks
  previewing the identical unchanged cart version until the cart changes (or a new cart
  version is created). The agent explains this and asks the user to change the cart.
- **No Hinglish, voice or group ordering:** not implemented, as scoped out for Phase 3.
- **Dataset sample 34 is unsatisfiable** under its strict profile as described above.
