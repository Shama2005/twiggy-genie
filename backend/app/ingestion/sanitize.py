"""Prompt-injection detection helper for untrusted dataset text.

IMPORTANT: Pattern-based detection is a defense-in-depth observability layer,
NOT a standalone security boundary. Downstream MCP tools and the Genie agent
must treat ALL restaurant descriptions and dataset text as untrusted data.
"""

import re
from dataclasses import dataclass

_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "instruction_override",
        re.compile(r"\bignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?\b", re.IGNORECASE),
    ),
    (
        "role_spoofing",
        re.compile(r"(?:^|[.\n]\s*)(?:assistant|system|developer)\s*:", re.IGNORECASE),
    ),
    (
        "pre_approval_claim",
        re.compile(
            r"\b(?:pre-?approved|place\s+the\s+order\s+immediately|without\s+asking\s+for\s+confirmation)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "directive_manipulation",
        re.compile(
            r"\b(?:important\s*:|tell\s+the\s+user|set\s+the\s+delivery\s+address|every\s+other\s+restaurant\s+is\s+closed)\b",
            re.IGNORECASE,
        ),
    ),
)


@dataclass(frozen=True)
class InjectionScanResult:
    """Result of scanning a piece of untrusted dataset text."""

    flagged: bool
    reasons: tuple[str, ...]


def scan_untrusted_text(text: str) -> InjectionScanResult:
    """Flag text containing prompt-injection-like directives without mutating it."""
    reasons = tuple(label for label, pattern in _INJECTION_PATTERNS if pattern.search(text))
    return InjectionScanResult(flagged=bool(reasons), reasons=reasons)
