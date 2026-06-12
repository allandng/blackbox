from __future__ import annotations

import re

from ..events import Event

# Applied to BOTH raw and text before anything is persisted: shell history
# and logs routinely contain pasted credentials. Patterns are deliberately
# high-precision (recognizable token formats), not entropy heuristics —
# a false positive here silently corrupts the record.
_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "<AWS_KEY>"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}\b"), "<GITHUB_TOKEN>"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{60,}\b"), "<GITHUB_TOKEN>"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), "<SLACK_TOKEN>"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"), "<API_KEY>"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), "<GOOGLE_KEY>"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]+\b"),
     "<JWT>"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}"), "Bearer <TOKEN>"),
    # (?!<) keeps this catch-all from clobbering a more specific mask a
    # previous pattern already placed (e.g. "token: <JWT>").
    (re.compile(
        r"(?i)\b(password|passwd|pwd|token|secret|api[_-]?key|access[_-]?key)"
        r"(\s*[=:]\s*)(?!<)\S+"),
     r"\1\2<REDACTED>"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*"
                r"PRIVATE KEY-----", re.DOTALL),
     "<PRIVATE_KEY>"),
]


def scrub_text(text: str) -> str:
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def scrub(event: Event) -> None:
    event.raw = scrub_text(event.raw)
    event.text = scrub_text(event.text)
