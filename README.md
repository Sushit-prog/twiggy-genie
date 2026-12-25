# Twiggy Genie

P0 foundation for an MCP-powered food ordering platform: Python project structure,
strict Pydantic domain models, a deterministic dataset loader/validator, a static
prompt-injection audit, a PostgreSQL-compatible SQLAlchemy schema definition, and tests.

P0 does **not** implement the AI agent, MCP server, frontend, or commerce endpoints.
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

## Lint and tests

```powershell
uv run ruff check .
uv run pytest
```
