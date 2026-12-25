# Architecture

P0 establishes the data foundation only. This document describes the implemented
boundaries and the planned system boundaries for later phases. Nothing outside P0 is
implemented here.

## Implemented boundaries (P0)

```
dataset (data/twiggy_genie_v1/, read-only)
    -> config.py (paths, observed bounds, expected counts)
    -> data/loader.py (strict JSON + CSV parsing -> validated Pydantic bundle)
    -> data/validation.py (11 deterministic integrity checks)
    -> data/injection.py (static regex audit of descriptions)
    -> data/audit.py (SHA-256 fingerprints, distributions, report serialization)
    -> cli.py (`twiggy-audit`)
                       |
                       -> reports/dataset_audit.json (deterministic, byte-reproducible)

models/catalog.py  (Restaurant, Dish, UserProfile, EvaluationIntent, enums)
models/audit.py    (CheckResult, Fingerprint, InjectionFinding, AuditReport)
db/schema.py       (PostgreSQL-compatible ORM tables, definitions only)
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
- **PostgreSQL-compatible schema (definitions only).** `Numeric`, `Boolean`, `SmallInteger`,
  `Text`, `String`, and `JSON().with_variant(JSONB, "postgresql")` with foreign keys and
  indexes. No engine, connection, migration, or seeding in P0.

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
| Persistence / seeding | Load the audited catalog into PostgreSQL via `db/schema.py` | Planned |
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
