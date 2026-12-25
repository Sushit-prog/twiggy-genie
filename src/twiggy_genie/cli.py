from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from twiggy_genie.config import DEFAULT_REPORT_PATH, data_dir
from twiggy_genie.data.audit import build_audit_report, write_audit_report
from twiggy_genie.data.loader import DatasetLoadError


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Audit the Twiggy Genie dataset deterministically."
    )
    parser.add_argument("--data-dir", type=Path, default=None, help="Dataset directory override.")
    parser.add_argument(
        "--output", type=Path, default=DEFAULT_REPORT_PATH, help="Audit report path."
    )
    args = parser.parse_args(argv)

    try:
        report = build_audit_report(data_dir(args.data_dir))
    except (DatasetLoadError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2

    output = write_audit_report(report, args.output)
    print(
        f"Dataset audit: {report.counts['restaurants']} restaurants, "
        f"{report.counts['dishes']} dishes, {report.counts['intents']} intents; "
        f"integrity_passed={report.integrity_passed}; "
        f"injection_findings={report.injection_summary['total_findings']}; "
        f"report={output}"
    )
    return 0 if report.integrity_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
