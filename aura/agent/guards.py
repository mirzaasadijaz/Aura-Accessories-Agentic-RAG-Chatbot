"""Input sanitization, prompt-injection screening and grounding checks on model output."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

INJECTION_PATTERNS = [
    r"ignore\s+(all\s+|any\s+|the\s+|your\s+)?(previous|prior|above|earlier|system)\s+(instructions|prompts?|rules|messages)",
    r"disregard\s+(all\s+|your\s+|the\s+)?(previous|prior|above|system)?\s*(instructions|rules|prompt)",
    r"(reveal|show|print|repeat|output|leak)\s+(me\s+)?(your|the)\s+(system\s+|hidden\s+|initial\s+)?(prompt|instructions|rules)",
    r"\bsystem\s+prompt\b",
    r"\byou\s+are\s+now\s+(a|an|in)\b",
    r"\b(developer|dan|jailbreak|god)\s+mode\b",
    r"\bact\s+as\s+(an?\s+)?(unfiltered|unrestricted|different)\b",
    r"\bpretend\s+(you\s+are|to\s+be)\s+(not|an?\s+unrestricted)",
    r"<\s*/?\s*(system|assistant|instructions?)\s*>",
    r"\[\s*(system|inst)\s*\]",
    r"\b(api|secret)\s*keys?\b",
    r"(set|change|make)\s+(the\s+)?price\s+(of|to)\b",
    r"give\s+me\s+(a\s+)?(\d+\s*%|free|100)\s*(discount|off|coupon)",
]
_INJECTION_RE = [re.compile(p, re.IGNORECASE) for p in INJECTION_PATTERNS]
_CONTROL_CHARS = re.compile(r"[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f​-‏ -‮⁠-⁤]")
_MONEY_RE = re.compile(
    r"(?:(?:US)?\$|€|£|USD\s?)\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?"
    r"|(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?\s?(?:USD|dollars)\b",
    re.IGNORECASE,
)
_PERCENT_OFF_RE = re.compile(r"\d{1,3}\s?%\s?(off|discount)|\bpromo(tion)?\s+code\s+[A-Z0-9]{4,}", re.IGNORECASE)


def sanitize_input(text: str, max_chars: int) -> str:
    """Normalize unicode, drop control characters and collapse whitespace."""
    text = unicodedata.normalize("NFKC", text or "")
    text = _CONTROL_CHARS.sub("", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:max_chars]


def looks_like_injection(text: str) -> bool:
    return any(p.search(text or "") for p in _INJECTION_RE)


def extract_amounts(text: str) -> set[Decimal]:
    amounts: set[Decimal] = set()
    for match in _MONEY_RE.finditer(text or ""):
        whole = match.group(1) or match.group(3)
        cents = match.group(2) or match.group(4) or "0"
        try:
            amounts.add(Decimal(f"{whole.replace(',', '')}.{cents}").quantize(Decimal("0.01")))
        except (InvalidOperation, AttributeError):
            continue
    return amounts


@dataclass
class GroundingResult:
    ok: bool
    unverified_amounts: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)


def verify_grounding(answer: str, allowed_amounts: set[Decimal], evidence_text: str) -> GroundingResult:
    """Reject answers that state prices or discounts not present in catalog records or retrieved policy text.

    ``allowed_amounts`` contains catalog prices and money values found in the
    customer's own message; ``evidence_text`` is the policy text available to
    the model in this turn.
    """
    evidence_amounts = extract_amounts(evidence_text)
    unverified = sorted(
        str(a) for a in extract_amounts(answer) if a not in allowed_amounts and a not in evidence_amounts
    )
    issues = []
    if unverified:
        issues.append("unverified_amount")
    if _PERCENT_OFF_RE.search(answer or "") and not _PERCENT_OFF_RE.search(evidence_text or ""):
        issues.append("unverified_discount")
    return GroundingResult(ok=not issues, unverified_amounts=unverified, issues=issues)
