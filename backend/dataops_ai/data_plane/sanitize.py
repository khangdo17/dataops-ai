"""Single deterministic sanitization step for untrusted upstream free text (SECURITY.md 6.1).

Applied at the data-plane boundary before anything is persisted: credential-pattern redaction,
stack-trace reduction, truncation. The pattern list is a v1 starting set, not exhaustive.
"""

from __future__ import annotations

import re

MAX_TEXT_LENGTH = 2000
POLL_ERROR_MAX_LENGTH = 200

_REDACTED = "[REDACTED]"
_PATTERNS = (
    # scheme://user:pass@host
    (re.compile(r"(://)[^/\s:@]+:[^/\s@]+@"), r"\1" + _REDACTED + "@"),
    # key=value / key: value style secrets
    (
        re.compile(
            r"(?i)\b(api[_-]?key|apikey|secret|password|passwd|token|authorization)\b"
            r"(\s*[=:]\s*)(?:Bearer\s+)?[^\s,;&\"'}]+"
        ),
        r"\1\2" + _REDACTED,
    ),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+"), "Bearer " + _REDACTED),
    # JWT shape: three base64url segments
    (re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\b"), _REDACTED),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), _REDACTED),
)
_FRAME = re.compile(r'^\s*(File ".*"|at\s+\S+.*\(.*\)|Traceback)', re.MULTILINE)


def _reduce_stack_trace(text: str) -> str:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) > 2 and len(_FRAME.findall(text)) >= 2:
        return f"{lines[0].strip()} ... {lines[-1].strip()}"
    return text


def sanitize_text(value: object, max_length: int = MAX_TEXT_LENGTH) -> str | None:
    """Return redacted, stack-reduced, truncated text; None for None. Never raises."""
    if value is None:
        return None
    text = value if isinstance(value, str) else str(value)
    text = _reduce_stack_trace(text)
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    text = text.replace("\x00", "")
    if len(text) > max_length:
        text = text[: max_length - 3] + "..."
    return text


def sanitize_json(value: object, max_length: int = MAX_TEXT_LENGTH, _depth: int = 0) -> object:
    """Sanitize every nested string of a JSON-like value (bounded depth)."""
    if _depth > 8:
        return None
    if isinstance(value, str):
        return sanitize_text(value, max_length)
    if isinstance(value, list):
        return [sanitize_json(v, max_length, _depth + 1) for v in value[:200]]
    if isinstance(value, dict):
        return {str(k)[:100]: sanitize_json(v, max_length, _depth + 1) for k, v in value.items()}
    return value
