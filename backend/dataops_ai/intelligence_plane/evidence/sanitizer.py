"""Second sanitization pass for any free text that reaches an embedding or a prompt.

The data plane already sanitizes upstream text at ingestion (``data_plane.sanitize``); this is an
independent, stricter pass at the AI boundary (defence in depth): control-character strip,
credential/JWT/URL-userinfo/long-token redaction, stack-trace reduction, hard length cap. It is a
v1 pattern set, not a guarantee; the allowlist in ``builder`` is the primary control.
"""

from __future__ import annotations

import re

from dataops_ai.data_plane.sanitize import sanitize_text as _first_pass

MAX_CHARS = 2000
REDACTED = "[REDACTED]"

_CONTROL = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]"
)
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_LONG_TOKEN = re.compile(r"(?<![A-Za-z0-9+/_=-])[A-Za-z0-9+/_=-]{32,}(?![A-Za-z0-9+/_=-])")
_PATTERNS = (
    (re.compile(r"(://)[^/\s:@]+(?::[^/\s@]*)?@"), r"\1" + REDACTED + "@"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"), REDACTED),
    (re.compile(r"\b(?:ghp|gho|ghs|ghu|github_pat)_[A-Za-z0-9_]{16,}"), REDACTED),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), REDACTED),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"), REDACTED),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer " + REDACTED),
    (
        re.compile(
            r"(?i)\b(api[_-]?key|secret|password|passwd|pwd|token|authorization|credential)s?\b"
            r"(\s*[=:]\s*)[^\s,;&\"'}]+"
        ),
        r"\1\2" + REDACTED,
    ),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), REDACTED),
)
_TRACE_HEAD = re.compile(r"Traceback \(most recent call last\):")
_FRAME_LINE = re.compile(r'^\s*(File ".*", line \d+|at\s+\S.*|\.\.\.\s*\d+ more)')


def _reduce_trace(text: str) -> str:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    frames = [ln for ln in lines if _FRAME_LINE.match(ln)]
    if len(frames) >= 2 or _TRACE_HEAD.search(text):
        tail = next((ln for ln in reversed(lines) if not _FRAME_LINE.match(ln)), lines[-1])
        head = next((ln for ln in lines if not _FRAME_LINE.match(ln)), lines[0])
        if head.strip() == tail.strip():
            return f"{head.strip()} [stack trace reduced]"
        return f"{head.strip()} [stack trace reduced] {tail.strip()}"
    return text


def _redact_long_tokens(text: str) -> str:
    keep = [m.span() for m in _UUID.finditer(text)]

    def repl(m: re.Match[str]) -> str:
        s, e = m.span()
        if any(a <= s and e <= b for a, b in keep):
            return m.group(0)
        tok = m.group(0)
        # all-letters/dashes words (e.g. long identifiers with hyphens) are not secret-shaped
        if not re.search(r"\d", tok) and re.fullmatch(r"[A-Za-z_-]+", tok):
            return tok
        return REDACTED

    return _LONG_TOKEN.sub(repl, text)


def sanitize(value: object, max_chars: int = MAX_CHARS) -> str:
    """Return redacted, control-stripped, trace-reduced, length-capped text ('' for None)."""
    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    text = _first_pass(text, max_chars * 4) or ""
    text = _CONTROL.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    text = _reduce_trace(text)
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    text = _redact_long_tokens(text)
    text = re.sub(r"[ \t]{3,}", "  ", text)
    if len(text) > max_chars:
        text = text[: max_chars - 15].rstrip() + " [truncated]"
    return text


def looks_secret_shaped(text: str) -> bool:
    """True if redaction would change ``text`` (it still contains a secret-shaped string).
    Used to reject model output; already-redacted markers do not count."""
    probe = text
    for pattern, repl in _PATTERNS:
        probe = pattern.sub(repl, probe)
    return _redact_long_tokens(probe) != text


_DELIMS = (
    (re.compile(r"<<<"), "\u2039\u2039\u2039"),
    (re.compile(r">>>"), "\u203a\u203a\u203a"),
    (re.compile(r"<\|"), "\u2039|"),
    (re.compile(r"\|>"), "|\u203a"),
    (re.compile(r"(?i)\b(BEGIN|END)[_ ]?(DATA|EVIDENCE|CHUNK)\b"), r"\1-\2"),
    (re.compile(r"```"), "'''"),
)


def neutralize_delimiters(text: str) -> str:
    """Make prompt-delimiter lookalikes inert so data cannot close its own block."""
    for pattern, repl in _DELIMS:
        text = pattern.sub(repl, text)
    return text
