from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from pathlib import Path

from twiggy_genie.cli import main
from twiggy_genie.config import DATASET_FILES
from twiggy_genie.data.audit import build_audit_report, sha256_fingerprints, write_audit_report


def test_fingerprints_match_original_files(dataset_root: Path) -> None:
    fingerprints = sha256_fingerprints(dataset_root)
    assert [item.file for item in fingerprints] == list(DATASET_FILES)
    for item in fingerprints:
        raw = (dataset_root / item.file).read_bytes()
        assert item.sha256 == hashlib.sha256(raw).hexdigest()
        assert item.size_bytes == len(raw)


def test_audit_report_contains_counts_checks_and_findings(dataset_root: Path) -> None:
    report = build_audit_report(dataset_root)
    assert report.counts["restaurants"] == 120
    assert report.counts["dishes"] == 3000
    assert report.counts["intents"] == 40
    assert report.counts["files_fingerprinted"] == 6
    assert report.counts["failed_integrity_checks"] == 0
    assert report.integrity_passed is True
    assert len(report.checks) == 11
    assert report.injection_summary["total_findings"] == 12
    assert report.injection_summary["affected_restaurant_ids"] == [
        "R023",
        "R041",
        "R058",
        "R096",
        "R111",
        "R118",
    ]
    assert report.distributions["restaurant_price_band"] == {"1": 29, "2": 56, "3": 35}
    assert report.distributions["dish_spice_level"]["0"] == 430


def test_repeated_audit_reports_are_byte_identical(dataset_root: Path, tmp_path: Path) -> None:
    first = write_audit_report(build_audit_report(dataset_root), tmp_path / "first.json")
    second = write_audit_report(build_audit_report(dataset_root), tmp_path / "second.json")
    assert first.read_bytes() == second.read_bytes()
    assert b"\r\n" not in first.read_bytes()


def test_cli_succeeds_on_valid_dataset(dataset_root: Path, tmp_path: Path) -> None:
    output = tmp_path / "audit.json"
    assert main(["--data-dir", str(dataset_root), "--output", str(output)]) == 0
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["integrity_passed"] is True
    assert payload["injection_summary"]["total_findings"] == 12


def test_cli_returns_one_on_integrity_failure(
    dataset_copy: Callable[[object], Path],
    tmp_path: Path,
) -> None:
    root = dataset_copy(lambda path: (path / "dishes.json").write_text("[]", encoding="utf-8"))
    output = tmp_path / "failed_audit.json"
    assert main(["--data-dir", str(root), "--output", str(output)]) == 1
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["integrity_passed"] is False
    assert payload["counts"]["failed_integrity_checks"] > 0


def test_cli_returns_two_on_missing_dataset(tmp_path: Path) -> None:
    assert (
        main(["--data-dir", str(tmp_path / "missing"), "--output", str(tmp_path / "out.json")])
        == 2
    )
