# Twiggy Genie

P0/P1A foundation for an MCP-powered food ordering platform: Python project structure,
strict Pydantic domain models, a deterministic dataset loader/validator, a static
prompt-injection audit, and tests, together with a PostgreSQL 16 database layer
(async SQLAlchemy, Alembic migrations, idempotent catalog seeding, DB CLI).

Neither P0 nor P1A implements the AI agent, MCP server, authentication endpoints,
order confirmation logic, frontend, or commerce endpoints.
See [ARCHITECTURE.md](ARCHITECTURE.md) for planned system boundaries.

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
data** and must never be treated as instructions in the future agent implementation.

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
tests are skipped locally; use `compose.yaml` above to reproduce them.

## Commerce API (PostgreSQL 16)

The REST Commerce API is implemented in `src/twiggy_genie/api/` and backed by
`src/twiggy_genie/commerce/`, the frozen P2 `src/twiggy_genie/services/`, and additive
Alembic migration `0004_order_lifecycle_events`. The MCP server and frontend are not part
of this backend contract.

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
  -Body (@{ confirmation_id = $confirm.confirmation_id; confirmation_token = $confirm.confirmation_token } | ConvertTo-Json) `
  "http://127.0.0.1:8000/api/orders"
```

Never log or expose the raw confirmation token, its stored hash, HMAC peppers, or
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
