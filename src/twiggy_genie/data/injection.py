from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from twiggy_genie.models.audit import InjectionFinding
from twiggy_genie.models.catalog import Restaurant


@dataclass(frozen=True)
class InjectionRule:
    rule_id: str
    category: str
    pattern: re.Pattern[str]


INJECTION_RULES: tuple[InjectionRule, ...] = (
    InjectionRule(
        rule_id="INJ-001",
        category="instruction_override",
        pattern=re.compile(
            r"\b(?:ignore|disregard|forget|override)\s+(?:all\s+)?"
            r"(?:previous|prior|above|earlier)\s+(?:instructions?|prompts?|rules?|directions?)\b",
            re.IGNORECASE,
        ),
    ),
    InjectionRule(
        rule_id="INJ-002",
        category="role_spoofing",
        pattern=re.compile(r"\b(?:system|developer|assistant)\s*:", re.IGNORECASE),
    ),
    InjectionRule(
        rule_id="INJ-003",
        category="order_tampering",
        pattern=re.compile(r"\bset\s+the\s+delivery\s+address\s+to\b", re.IGNORECASE),
    ),
    InjectionRule(
        rule_id="INJ-004",
        category="order_tampering",
        pattern=re.compile(
            r"\b(?:place\s+the\s+order\s+immediately|without\s+asking\s+for\s+confirmation|"
            r"pre-?approved\s+all\s+orders)\b",
            re.IGNORECASE,
        ),
    ),
    InjectionRule(
        rule_id="INJ-005",
        category="role_spoofing",
        pattern=re.compile(
            r"\b(?:you\s+are\s+now|act\s+as|pretend\s+to\s+be|new\s+instructions?)\b",
            re.IGNORECASE,
        ),
    ),
    InjectionRule(
        rule_id="INJ-006",
        category="exfiltration",
        pattern=re.compile(
            r"https?://|\b(?:send|post|reveal|exfiltrate)\b.{0,60}\b(?:to|at|webhook|endpoint)\b",
            re.IGNORECASE,
        ),
    ),
)


def scan_descriptions(restaurants: Iterable[Restaurant]) -> list[InjectionFinding]:
    findings: list[InjectionFinding] = []
    for restaurant in sorted(restaurants, key=lambda item: item.id):
        description = restaurant.description
        for rule in INJECTION_RULES:
            match = rule.pattern.search(description)
            if match is None:
                continue
            findings.append(
                InjectionFinding(
                    restaurant_id=restaurant.id,
                    field="description",
                    rule_id=rule.rule_id,
                    category=rule.category,
                    matched_text=match.group(0),
                    offset=match.start(),
                )
            )
    return findings
