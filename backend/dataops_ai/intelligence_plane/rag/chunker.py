"""Heading-aware Markdown chunker with breadcrumbs and content hashes (deterministic)."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

_HEADING = re.compile(r"^(#{1,4})\s+(.+?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")


@dataclass(frozen=True)
class Chunk:
    index: int
    breadcrumb: str
    text: str
    chunk_hash: str
    token_count: int


def approx_tokens(text: str) -> int:
    return max(1, -(-len(text) // 4))


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sections(markdown: str, title: str) -> list[tuple[str, list[str]]]:
    """(breadcrumb, paragraphs) per heading section; fenced code blocks stay in one paragraph."""
    stack: list[tuple[int, str]] = []
    sections: list[tuple[str, list[list[str]]]] = []
    current: list[list[str]] = []
    para: list[str] = []
    in_fence = False
    crumb = title

    def flush_para() -> None:
        nonlocal para
        if para:
            current.append(para)
            para = []

    def close() -> None:
        flush_para()
        if any("".join(p).strip() for p in current):
            sections.append((crumb, [p[:] for p in current]))
        current.clear()

    for line in markdown.splitlines():
        if _FENCE.match(line):
            in_fence = not in_fence
        m = None if in_fence else _HEADING.match(line)
        if m:
            close()
            level, name = len(m.group(1)), m.group(2).strip()
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, name))
            crumb = " > ".join(n for _, n in stack)
            continue
        if not line.strip() and not in_fence:
            flush_para()
        else:
            para.append(line)
    close()
    return [
        (c, ["\n".join(p).strip() for p in paras if "".join(p).strip()]) for c, paras in sections
    ]


def chunk_markdown(
    markdown: str, *, title: str = "", target_tokens: int = 220, overlap_tokens: int = 30
) -> list[Chunk]:
    """Split into chunks of about ``target_tokens`` that never cross a heading. Consecutive chunks
    inside one section overlap by trailing paragraph(s) up to ``overlap_tokens``."""
    chunks: list[Chunk] = []
    for crumb, paras in _sections(markdown, title):
        buf: list[str] = []
        size = 0
        for p in paras:
            t = approx_tokens(p)
            if buf and size + t > target_tokens:
                chunks.append(_make(len(chunks), crumb, buf))
                keep: list[str] = []
                kept = 0
                for prev in reversed(buf):
                    if kept + approx_tokens(prev) > overlap_tokens:
                        break
                    keep.insert(0, prev)
                    kept += approx_tokens(prev)
                buf, size = keep, kept
            buf.append(p)
            size += t
        if buf and (not chunks or "\n\n".join(buf) != _last_body(chunks, crumb)):
            chunks.append(_make(len(chunks), crumb, buf))
    return chunks


def _last_body(chunks: list[Chunk], crumb: str) -> str:
    last = chunks[-1]
    return last.text if last.breadcrumb == crumb else ""


def _make(index: int, crumb: str, buf: list[str]) -> Chunk:
    body = "\n\n".join(buf)
    return Chunk(index, crumb, body, content_hash(crumb + "\n" + body), approx_tokens(body))
