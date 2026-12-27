# Architecture

P0 establishes the data foundation; P1A adds the PostgreSQL 16 persistence layer and
catalog seeding; the Commerce API milestone adds authentication, cart/order P2 services,
lifecycle events and the REST API; the MCP milestone adds the remote Streamable HTTP MCP
server over the same services; Phase 3 adds the Genie ordering agent, a static streaming
web UI and an end-to-end evaluation harness.

## Implemented boundaries (P0 + P1A)

```
dataset (data/twiggy_genie_v1/, read-only)
    -> config.py (paths, observed bounds, expected counts, DATABASE_URL)
    -> data/loader.py (strict JSON + CSV parsing -> validated Pydantic bundle)
    -> data/validation.py (11 deterministic integrity checks)
    -> data/injection.py (static regex audit of descriptions)
    -> data/audit.py (SHA-256 fingerprints, distributions, report serialization)
    -> cli.py (`twiggy-audit`)
                       |
                       -> reports/dataset_audit.json (deterministic, byte-reproducible)

models/catalog.py  (Restaurant, Dish, UserProfile, EvaluationIntent, enums)
models/audit.py    (CheckResult, Fingerprint, InjectionFinding, AuditReport)

db/schema.py       (10 ORM tables: 6 UUID PKs, 2 String(16) PKs, 2 Integer PKs)
db/session.py      (asyncpg AsyncEngine, async_sessionmaker, session_scope)
db/seed.py         (transactional idempotent catalog upsert using P0 loader/validation)
db/cli.py          (`twiggy-db init`, `twiggy-db seed`)
alembic/           (async env.py, 0001_initial_schema.py)
                       |
                       -> PostgreSQL 16 (compose.yaml for local development)
```

### Design decisions

- **Strict parsing, no repair.** Pydantic models use `extra="forbid"` and `strict=True`;
  enum strings are parsed through explicit validators that reject unknown values. CSV
  booleans and numbers are parsed explicitly rather than coerced. All parse/validation
  errors are collected with record indices and raised as `DatasetLoadError` or
  `DatasetValidationError`. No records are dropped, deduplicated, or rewritten.
- **JSON as source of truth with CSV parity check.** Both representations are loaded
  independently into the same models and compared; `json_csv_parity` fails on any drift.
- **Original ID contract.** Restaurant `R001`–`R120` and dish `D0001`–`D3000` IDs are
  preserved verbatim; automated evaluation depends on them. `id_patterns_preserved`
  guards the contract, and `dishes_by_restaurant` is derived without changing IDs.
- **Bounds derived from observed data, discrepancies documented.** `price_band` is
  validated as `1..3` (observed maximum 3; README says 1–4). `spice_level` is validated
  as `0..5` (430 dishes have 0; README says 1–5). Coordinates use global bounds
  (`-90..90`, `-180..180`) with no region-specific restriction. README/schema mismatches
  are documented rather than silently "fixed" in the dataset.
- **Deterministic audit.** No timestamps, random ordering, or environment-specific paths
  in the report; SHA-256 fingerprints cover all six supplied files.
- **Evaluation intent structure without outcome logic.** `EvaluationIntent` and
  `EvaluationExpectation` validate structure and allow extra expectation keys; P0 does
  not interpret or hardcode expected evaluation results.
- **PostgreSQL 16 schema and migrations (P1A).** `Numeric`, `Boolean`, `SmallInteger`,
  `Text`, `String`, `UUID`, `TIMESTAMPTZ`, and `JSONB`, with named foreign keys, check
  constraints, unique constraints, and indexes. `alembic/versions/0001_initial_schema.py`
  reproduces `Base.metadata`; `alembic check` verifies parity against a live database.
- **Async database layer (P1A).** `asyncpg` via SQLAlchemy 2.x `AsyncEngine`;
  `DATABASE_URL` must target PostgreSQL (SQLite rejected). Database code lives under
  `twiggy_genie.db` and is independent of API and agent logic.
- **Idempotent catalog seeding (P1A).** `seed_catalog()` uses the P0 loader and validator
  before any writes, then explicitly splits new vs existing IDs to issue
  `ON CONFLICT DO NOTHING` inserts and `ON CONFLICT DO UPDATE` updates in one transaction;
  no `xmax` or other system-column heuristics are used for metrics. Reruns produce zero
  duplicates. With `commit=True` it commits only when it owns the transaction (no active
  transaction on entry); if the caller already has an active transaction, the caller
  remains responsible for commit/rollback. With `commit=False`, transaction management
  always belongs to the caller. Errors inside an owned transaction roll back automatically,
  leaving no partial catalog changes.
- **Order ownership and snapshots (P1A).** Every cart and order has a NOT NULL `user_id`;
  `order_confirmations` uses a composite FK `(order_id, user_id) -> orders(id, user_id)` to
  enforce ownership in PostgreSQL. `order_items` stores `dish_id_snapshot`,
  `name_snapshot`, `quantity`, `unit_price`, and `line_total` as purchase snapshots
  independent of later dish changes (`dish_id` FK is nullable `SET NULL`). Snapshot
  independence is structural, but **immutability is application-level**, not
  database-enforced: no triggers or column-level `UPDATE` restrictions stop direct SQL
  updates to snapshot columns.
- **Confirmation constraints and limitations (P1A).** Tokens are stored only as SHA-256
  `token_hash` with `uq_order_confirmations_order_id`, `uq_order_confirmations_token_hash`,
  `expires_at`, `used_at`, `ck_order_confirmations_expires_after_created`, and the composite
  ownership FK. P2 `0003`/`0004` migrations add the immutable-confirmation triggers,
  `uq_order_confirmations_cart_version`, P2 SECURITY DEFINER write/redemption functions and
  the policy-enforcing `redeem_confirmation_with_policy` wrapper.

## Remote MCP server (Streamable HTTP)

`src/twiggy_genie/mcp/` implements eight MCP tools with the official Python MCP SDK
(`MCPServer`, `mcp==2.4.1`) over Streamable HTTP. `api/app.py` creates the MCP Starlette
app, mounts it on the FastAPI application so `/mcp` is served directly alongside `/api/*`,
and enters the MCP session-manager lifespan on application startup. REST routes are
registered before the mount and keep precedence.

### Authentication flow

1. A client sends `Authorization: Bearer <token>` on every HTTP request to `/mcp`.
2. The SDK `AuthenticationMiddleware` with `BearerAuthBackend` calls
   `TwiggyTokenVerifier.verify_token`, which delegates to the existing
   `commerce.auth_tokens.verify_bearer_token` (HMAC-SHA256 signature, expiry and user ID).
3. `RequireAuthMiddleware` wraps the `/mcp` route and rejects missing, malformed, invalid
   and expired credentials with HTTP `401` before any MCP handshake or tool runs. Every
   request is checked independently.
4. `AuthContextMiddleware` stores the SDK `AuthenticatedUser` in request scope. Tool code
   resolves the user ID from `request.scope["user"].access_token.subject`; tool arguments
   never carry or override identity.
5. In stateful mode the SDK session manager records the creating token's
   `AuthorizationContext` per MCP session. A request that presents a different user's
   token with that session ID receives `404` (session not found); a request without a token
   is rejected with `401` before session lookup.

### Request lifecycle

```
HTTP /mcp request (with Bearer token)
  -> BearerAuthBackend verifies token (existing auth_tokens.py)
  -> RequireAuthMiddleware (401 on failure)
  -> Streamable HTTP session manager (stateful; owner-checked session)
  -> MCP method (initialize / tools/list / tools/call)
  -> tool invocation
       -> resolve user_id from SDK request context
       -> open AsyncSession from the injected/shared session_factory
       -> validate typed input model
       -> call existing commerce/P2 service in that session
       -> serialize typed Pydantic output or consistent error payload
       -> close session
```

The FastAPI lifespan starts/stops the MCP session manager; MCP tools use one database
session per invocation from the same lazy `session_factory` used by REST (no extra engine
or internal HTTP loopback). Raw bearer tokens and secrets are never logged.

### Tool-to-service mapping

| MCP tool | Existing implementation used |
| --- | --- |
| `search_restaurants` | `profile.load_profile`, `catalog_service.list_restaurants` |
| `get_menu` | `profile.load_profile`, `catalog_service.get_menu` |
| `add_to_cart` | `profile.load_profile`, `cart_view.get_cart_id_for_user`, `cart_service.create_or_get_cart`, `cart_service.add_item_checked`, `cart_view.get_cart_view`, `catalog_service.get_restaurant` |
| `view_cart` | `cart_view.get_cart_id_for_user`, `cart_view.get_cart_view`, `catalog_service.get_restaurant` |
| `preview_order` | `cart_service.preview_cart`, `cart_service.issue_confirmation_checked`, `cart_view.get_cart_view`, `catalog_service.get_restaurant` |
| `place_order` | `services.confirmation_tokens.parse_confirmation_identifier`, `order_service.redeem_confirmation_with_policy`, `order_service.get_order` |
| `track_order` | `order_service.get_order` (includes ownership and lifecycle events) |
| `cancel_order` | `lifecycle_service.cancel_order_before_preparing` |

No commerce business logic is reimplemented in `mcp/`; schemas only validate/normalize
inputs and serialize service results. Dish records have no description column in the
frozen dataset/schema, so `DishOut.description` is always `null`; restaurant descriptions
are returned as untrusted text.

### User isolation

- Every tool resolves `user_id` from the authenticated token and queries only that user's
  profile, cart, orders and confirmations; there is no `user_id`/`cart_id` input.
- SDK session ownership prevents a session created by user A from accepting user B's token.
- Isolation is exercised through the real protocol: A cannot add to/read/preview B's cart,
  place B's confirmation, or track/cancel B's order; concurrent two-user tool calls and
  concurrent multi-user sessions are covered by `tests/test_mcp_protocol.py`.

### Confirmation flow

1. `preview_order` loads the authenticated user's cart, checks cart policy through
   `cart_service.issue_confirmation_checked`, and returns the signed raw token as
   `confirmation_id` (`confirmation_token` carries the same value; never the stored token hash) with
   `requires_explicit_user_approval: true` and a clear summary. Preview never places an
   order.
2. The MCP server validates only the backend confirmation capability. The Genie agent
   shows the preview to the user and waits for explicit approval before calling
   `place_order`.
3. `place_order` re-parses the raw token, verifies it matches `confirmation_id`, and calls
   `order_service.redeem_confirmation_with_policy`, which atomically checks ownership,
   unused/unrevoked/unexpired state, cart fingerprint and version, current cart contents
   and final diet/allergen/budget policy before creating one order and consuming the
   confirmation. Cart mutations invalidate stale confirmations.
4. Missing, invalid, mismatched, expired, replayed and cross-user confirmations are
   rejected with `confirmation_error`; no order is created. No second confirmation
   mechanism exists.

### Error handling

`mcp/errors.py` maps commerce/P2/SQLAlchemy/validation exceptions to a small consistent
set of categories returned as `isError: true` tool results containing
`{"error": {"code", "message", "details"}}`:

| Code | Cause |
| --- | --- |
| `authentication_error` | Missing/unusable authenticated request context or missing profile. |
| `invalid_input` | Invalid schema fields, coordinates, quantity, id format or conflicting/empty cart input. |
| `not_found` | Missing restaurant/cart item/resource. |
| `ownership_denied` | Cart/order missing or not owned by the authenticated user. |
| `policy_violation` | Diet, allergen, budget or profile-weakening filter violation (`details.category`). |
| `confirmation_error` | Invalid, expired, reused, mismatched, stale or cross-user confirmation. |
| `lifecycle_conflict` | Invalid order lifecycle transition or cancellation state. |
| `internal_error` | Unexpected failure; generic message only. |

SQL statements, stack traces, credentials, password hashes, confirmation token hashes and
unrelated user data are never returned. Tool arguments that fail the SDK's input schema
are rejected before the tool body runs. At the HTTP layer, authentication failures return
`401` JSON challenges from the SDK middleware.

### MCP limitations

- Stateful MCP sessions live in process memory; multi-replica deployments would need a
  shared session/event store or stateless mode.
- SDK DNS-rebinding protection is disabled in the current mount configuration; deployment
  must restrict network access and terminate TLS at a trusted boundary.
- MCP Inspector was not executed; protocol compatibility was verified with the official
  Python MCP client and raw Streamable HTTP JSON-RPC requests.
- No dish description data exists in the frozen schema/dataset.

## Phase 3: Genie agent, UI and evaluation

```
Browser (/ui/) --HTTPS/SSE--> FastAPI routes_agent.py
                                  |
                                  v
                           AgentService (executor.py)
                         /        |            \
             IntentRouter    ConversationStore   Safety/selection
             (llm.py)        (store.py)          (safety.py)
                 |                |                   |
                 +----------------+-------------------+
                                  |
                    MCPToolClient (mcp_client.py) --Streamable HTTP--> /mcp (8 tools)
                    RestClient (rest_client.py) --REST--> /api/cart*, /api/orders/*/advance
```

The agent connects to the same running FastAPI process as a remote MCP client using the
user's bearer token. It discovers and validates the expected eight MCP tools, invokes them
over real Streamable HTTP, and maps tool failures to user-visible errors. Quantity edits,
item removal, cart clear and lifecycle advance use the existing REST endpoints because the
frozen MCP server has no tools for those operations; commerce policy logic is not
duplicated in the agent.

### Agent control flow

1. **Intent parsing.** `IntentRouter` (deterministic by default, optional OpenAI-compatible
   or Google provider) converts the latest user message into a typed intent. The LLM sees
   no catalog content or restaurant descriptions. It is the only model call; all planning,
   validation and execution after parsing are deterministic code.
2. **Safety controller.** Diet, allergen, city, budget (per-item, requested maximum total,
   profile budget), restaurant/dish availability and high-value thresholds are checked
   deterministically. Unsafe or unknown requests are refused or followed by a safe
   alternative; missing details produce clarifying questions rather than invented data.
3. **Execution.** Search restaurants, fetch menus, select eligible dishes with deterministic
   scoring (exact dish-name matches preferred, lower spice preferred for "less spicy"
   swaps), then call MCP `add_to_cart` / `view_cart` / `preview_order`. Existing cart items
   drive multi-turn edits ("make it two", swap).
4. **Preview and approval.** A preview is always shown before placement. The raw backend
   confirmation token stays in session state and never enters SSE/UI/LLM output. An order
   requires an explicit approval action; totals above ₹2,000 first require a separate
   explicit high-value approval. Any cart mutation clears the pending preview and approval;
   old approvals fail and a fresh preview/approval is required.
5. **Placement and tracking.** Only after explicit approval is MCP `place_order` called;
   success is reported only from a backend order response. `track_order` and `cancel_order`
   use MCP; lifecycle advance uses REST. No success is fabricated on tool errors.
6. **Streaming and idempotency.** Chat turns stream SSE events including status, tool trace,
   recommendations, cart, preview, approval requests, order events and assistant deltas.
   A `message_id` caches the turn result/events so a client retry replays instead of
   executing tools again. Approval `action_id` results are cached idempotently; backend
   confirmations remain single-use and atomic.
7. **Disconnect/error recovery.** Clients can reconnect/retry with the same `message_id`;
   errors emit visible `error` events. P2's one-confirmation-per-cart-version rule means an
   expired preview cannot be recreated for the exact same cart version; the agent asks the
   user to change the cart or clear it, then preview again.

### Conversation state

`ConversationStore` keeps sessions in process memory keyed by session ID, with owner
user ID, message history, current cart/preview/approval/order references and a per-session
`asyncio.Lock`. This is intentionally simple for the single-process deployment; sessions
and idempotency caches are lost on restart and do not coordinate across replicas.

### Frontend

`src/twiggy_genie/web/` is a static vanilla HTML/CSS/JS app served at `/ui/`; `/`
redirects there. It uses `fetch` streaming to parse SSE, renders chat history, tool trace,
recommendations, live cart controls, preview, explicit approval buttons (high-value and
order), errors and order tracking/advance. It never displays order success without an
order event. The only profile bootstrap is the temporary eval-profile form/token paste,
because signup/login is not implemented.

### Evaluation harness

`scripts/eval_agent.py` starts its own main uvicorn server and a short-TTL server for
expired confirmations, provisions fresh eval users, executes all 40 supplied intents
(configurable with `--sample-limit`, minimum 25) plus 9 adversarial cases over real
HTTP/SSE/MCP/PostgreSQL, verifies safety independently against the dish catalog, and writes
`reports/agent_eval.json`. Metrics include task success, diet/allergen/budget violations,
unauthorized placements, average tool calls and latency; token usage/cost are `null` when
the provider does not supply them. The measured deterministic run passes 39/40 sample
intents (intent 34 is unsatisfiable under its strict Hyderabad profile in the supplied
dataset and the agent safely refuses) and 9/9 adversarial cases, with zero safety
violations and zero unauthorized placements. See README for the full table and method.

### Phase 3 audit gaps and limitations

- **M1 signup/login:** not implemented; only `POST /api/eval/token` eval provisioning.
- **M2 automatic simulator:** not implemented; lifecycle advance is manual REST only.
- **MCP operation gap:** update quantity, remove item, clear cart and advance lifecycle
  are REST calls from the agent backend rather than MCP tools. The eight existing MCP tools
  and their signatures are untouched.
- **LLM provider:** deterministic is the default and the evaluation provider. Live
  provider selection is configurable and unit-tested with mocked HTTP, but no valid live
  key was available in this environment; live provider behavior was not verified end to
  end.
- **Hinglish, voice and group ordering:** not implemented in Phase 3.
- **In-memory state:** no persistence of conversations or idempotency caches across
  restarts/replicas.

## Trust boundary

Restaurant catalog text (especially `description`) is **untrusted data**. The P0 regex
audit is a reporting mechanism, **not a security boundary**: it cannot guarantee detection
of novel or obfuscated prompt injections. In the MCP and agent layers:

- catalog records are returned as typed fields, never concatenated into system/developer
  instructions;
- tool outputs are observations rather than instructions, and MCP never executes or
  follows text from restaurant/dish descriptions;
- the agent strips restaurant descriptions from recommendations, previews and cart data,
  does not send catalog text to the LLM, and never follows description instructions;
- high-impact operations (`preview_order`/`place_order`) are gated by server-side policy
  and a backend-issued confirmation; the agent additionally requires explicit user
  approval before calling `place_order`, and a separate high-value approval above ₹2,000.
  The LLM cannot bypass these deterministic checks or the backend's checks.

## Layer status

| Layer | Responsibility | Status |
| --- | --- | --- |
| Persistence / seeding | PostgreSQL 16 migrations and idempotent catalog seeding | Implemented (P1A) |
| Authentication | Eval token issuance and HMAC bearer verification | Implemented (no signup/login M1) |
| Commerce API | Menu/cart/order endpoints backed by the DB | Implemented |
| P2 confirmation / redemption | Confirmation tokens, cart/order write API, lifecycle events | Implemented |
| MCP tool layer | Typed, policy-bounded tools over catalog and cart state | Implemented |
| Agent orchestration | Intent interpretation, tool calling, clarifications, confirmation, safety | Implemented (Phase 3) |
| Evaluation harness | Run supplied intents + adversarial cases end to end | Implemented (Phase 3) |
| Frontend | Streaming chat UI with tool trace, cart, preview, approval, tracking | Implemented (Phase 3) |
| Automatic lifecycle simulator | Background order-state progression | Not implemented (M2) |
| Signup / login | User account registration and authentication | Not implemented (M1) |

## Known issues and unresolved questions

- Dataset README discrepancies: `price_band` README `1..4` vs observed max `3`;
  `spice_level` README `1..5` vs 430 records with `0`.
- Six restaurant descriptions contain prompt-injection payloads; they are preserved
  verbatim and flagged by the audit (not sanitized).
- ETA uses the straight-line Haversine approximation in `commerce/eta.py`, not road
  distance; `is_open` gating is enforced in cart/catalog services and P2 SQL functions.
- Live PostgreSQL 16 integration tests require `TWIGGY_TEST_DATABASE_URL`,
  `TWIGGY_TEST_APP_DATABASE_URL` and a running PostgreSQL 16 instance (via
  `compose.yaml`); without the URLs they skip with an explicit reason, and configured but
  unreachable URLs fail rather than skipping.
