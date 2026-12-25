from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class CheckResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    passed: bool
    detail: str


class Fingerprint(BaseModel):
    model_config = ConfigDict(frozen=True)

    file: str
    size_bytes: int
    sha256: str


class InjectionFinding(BaseModel):
    model_config = ConfigDict(frozen=True)

    restaurant_id: str
    field: str
    rule_id: str
    category: str
    matched_text: str
    offset: int


class AuditReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    dataset_dir: str
    counts: dict[str, int]
    checks: list[CheckResult]
    distributions: dict[str, dict[str, int]]
    fingerprints: list[Fingerprint]
    injection_summary: dict[str, object]
    injection_findings: list[InjectionFinding]
    integrity_passed: bool
