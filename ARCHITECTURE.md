# Architecture

P0 establishes the data foundation; P1A adds the PostgreSQL 16 persistence layer and
catalog seeding. This document describes the implemented boundaries and the planned
system boundaries for later phases. Nothing outside P0/P1A is implemented here.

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
  ownership FK. Limitations: `token_hash` has no hex-format check, single-use (`used_at`)
  and expiry checks are not DB-enforced, `orders.confirmed_at` is not synchronized, and
  `order_id` is constrained only via the composite `(order_id, user_id)` FK. No
  confirmation logic exists yet.

## Trust boundary for future phases

Restaurant catalog text (especially `description`) is **untrusted data**. The P0 regex
audit is a reporting mechanism, **not a security boundary**: it cannot guarantee detection
of novel or obfuscated prompt injections. In the future agent layer:

- catalog records must be passed to models only as structured, delimited data, never
  concatenated into system/developer instructions;
- tool outputs must be treated as observations rather than instructions;
- high-impact operations (cart/order confirmation, delivery address changes) must be
  gated by explicit user confirmation and server-side policy, independent of catalog text.

## Planned boundaries (out of scope for P0)

| Layer | Responsibility | Status |
| --- | --- | --- |
| Persistence / seeding | PostgreSQL 16 migrations and idempotent catalog seeding | Implemented (P1A) |
| Authentication | User identity/credentials and auth endpoints | Planned |
| Commerce API | Menu/cart/order endpoints backed by the DB | Planned |
| MCP tool layer | Typed, policy-bounded tools over catalog and cart state | Planned |
| Agent orchestration | Intent interpretation, tool calling, clarifications, confirmation | Planned |
| Evaluation harness | Run the 40 intents end to end against the agent | Planned |
| Frontend | Chat UI | Planned |

## Known issues and unresolved questions

- Dataset README discrepancies: `price_band` README `1..4` vs observed max `3`;
  `spice_level` README `1..5` vs 430 records with `0`.
- Six restaurant descriptions contain prompt-injection payloads; they are preserved
  verbatim and flagged by the audit (not sanitized).
- ETA computation (`prep_minutes` + travel time) and `is_open` order gating are noted in
  the supplied README but belong to future commerce/agent phases.
- Live PostgreSQL 16 integration tests require `TWIGGY_TEST_DATABASE_URL` and a running
  PostgreSQL 16 instance (via `compose.yaml`); without it they skip with an explicit
  reason, and a configured but unreachable URL fails rather than skipping.
