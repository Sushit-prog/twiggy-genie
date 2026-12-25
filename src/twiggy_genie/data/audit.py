from __future__ import annotations

import hashlib
from collections import Counter
from pathlib import Path

from twiggy_genie.config import DATASET_FILES
from twiggy_genie.data.injection import scan_descriptions
from twiggy_genie.data.loader import DatasetBundle, load_dataset
from twiggy_genie.data.validation import validate_dataset
from twiggy_genie.models.audit import AuditReport, Fingerprint


def sha256_fingerprints(data_dir: Path | str) -> list[Fingerprint]:
    root = Path(data_dir)
    fingerprints: list[Fingerprint] = []
    for filename in DATASET_FILES:
        raw = (root / filename).read_bytes()
        fingerprints.append(
            Fingerprint(
                file=filename,
                size_bytes=len(raw),
                sha256=hashlib.sha256(raw).hexdigest(),
            )
        )
    return fingerprints


def _distribution(counter: Counter[str]) -> dict[str, int]:
    return {key: counter[key] for key in sorted(counter)}


def _build_distributions(bundle: DatasetBundle) -> dict[str, dict[str, int]]:
    return {
        "restaurant_city": _distribution(Counter(str(r.city) for r in bundle.restaurants)),
        "restaurant_cuisine": _distribution(Counter(r.cuisine for r in bundle.restaurants)),
        "restaurant_price_band": _distribution(Counter(str(r.price_band) for r in bundle.restaurants)),
        "restaurant_is_open": _distribution(Counter(str(r.is_open) for r in bundle.restaurants)),
        "dish_veg_type": _distribution(Counter(str(d.veg_type) for d in bundle.dishes)),
        "dish_jain_friendly": _distribution(Counter(str(d.jain_friendly) for d in bundle.dishes)),
        "dish_spice_level": _distribution(Counter(str(d.spice_level) for d in bundle.dishes)),
        "dish_allergens": _distribution(
            Counter(str(allergen) for dish in bundle.dishes for allergen in dish.allergens)
        ),
        "intent_profile_diet": _distribution(Counter(str(i.profile.diet) for i in bundle.intents)),
        "intent_expect_keys": _distribution(
            Counter(
                key
                for intent in bundle.intents
                for key in (intent.expect.model_fields_set | set(intent.expect.model_extra or {}))
            )
        ),
    }


def build_audit_report(data_dir: Path | str | None = None) -> AuditReport:
    bundle = load_dataset(data_dir)
    checks = validate_dataset(bundle)
    findings = scan_descriptions(bundle.restaurants)
    affected = sorted({finding.restaurant_id for finding in findings})
    return AuditReport(
        dataset_dir=bundle.paths.root.name,
        counts={
            "restaurants": len(bundle.restaurants),
            "dishes": len(bundle.dishes),
            "intents": len(bundle.intents),
            "files_fingerprinted": len(DATASET_FILES),
            "integrity_checks": len(checks),
            "failed_integrity_checks": sum(1 for check in checks if not check.passed),
        },
        checks=checks,
        distributions=_build_distributions(bundle),
        fingerprints=sha256_fingerprints(bundle.paths.root),
        injection_summary={
            "total_findings": len(findings),
            "affected_restaurant_count": len(affected),
            "affected_restaurant_ids": affected,
            "findings_by_rule": _distribution(Counter(f.rule_id for f in findings)),
            "findings_by_category": _distribution(Counter(f.category for f in findings)),
        },
        injection_findings=findings,
        integrity_passed=all(check.passed for check in checks),
    )


def write_audit_report(report: AuditReport, output_path: Path | str) -> Path:
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
    return target
