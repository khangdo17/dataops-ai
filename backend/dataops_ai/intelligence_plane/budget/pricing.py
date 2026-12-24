"""Prices and cost arithmetic. Missing or ambiguous prices fail closed (``NO_PRICE``)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal

from dataops_ai.intelligence_plane.budget.errors import NoPrice

_MTOK = Decimal(1_000_000)
_QUANT = Decimal("0.000001")


@dataclass(frozen=True)
class Price:
    model: str
    kind: str
    input_per_mtok: Decimal
    cached_input_per_mtok: Decimal | None
    output_per_mtok: Decimal | None
    as_of: str

    def snapshot(self) -> dict[str, str | None]:
        def s(v: Decimal | None) -> str | None:
            return None if v is None else str(v)

        return {
            "model": self.model,
            "kind": self.kind,
            "input_per_mtok": s(self.input_per_mtok),
            "cached_input_per_mtok": s(self.cached_input_per_mtok),
            "output_per_mtok": s(self.output_per_mtok),
            "as_of": self.as_of,
        }

    @classmethod
    def from_snapshot(cls, snap: dict) -> Price:
        def d(v):
            return None if v is None else Decimal(str(v))

        return cls(
            snap["model"],
            snap["kind"],
            Decimal(str(snap["input_per_mtok"])),
            d(snap.get("cached_input_per_mtok")),
            d(snap.get("output_per_mtok")),
            str(snap.get("as_of", "")),
        )


def require_price(row, kind: str) -> Price:
    """``row`` is an ``LlmModelPrice`` or None. Zero/absent prices are ambiguous -> ``NoPrice``."""
    if row is None:
        raise NoPrice("no price row for the model")
    if row.kind != kind:
        raise NoPrice(f"price row is kind {row.kind}, needed {kind}")
    if row.input_per_mtok is None or Decimal(row.input_per_mtok) <= 0:
        raise NoPrice("input price missing or zero")
    if kind == "chat" and (row.output_per_mtok is None or Decimal(row.output_per_mtok) <= 0):
        raise NoPrice("output price missing or zero")
    return Price(
        row.model,
        row.kind,
        Decimal(row.input_per_mtok),
        None if row.cached_input_per_mtok is None else Decimal(row.cached_input_per_mtok),
        None if row.output_per_mtok is None else Decimal(row.output_per_mtok),
        str(row.as_of),
    )


def estimate_tokens(text: str) -> int:
    """Conservative budgeting estimate (no tokenizer download): ceil(chars / 3)."""
    return math.ceil(len(text) / 3)


def _ceil(value: Decimal) -> Decimal:
    return value.quantize(_QUANT, rounding=ROUND_CEILING)


def worst_case_cost(price: Price, est_input_tokens: int, max_output_tokens: int) -> Decimal:
    """Reservation amount: every input token uncached plus the full output cap."""
    out = price.output_per_mtok or Decimal(0)
    return _ceil((price.input_per_mtok * est_input_tokens + out * max_output_tokens) / _MTOK)


def actual_cost(
    price: Price, input_tokens: int, cached_input_tokens: int, output_tokens: int
) -> Decimal:
    """Actual cost from provider usage (reasoning tokens are already inside output tokens)."""
    cached = min(max(cached_input_tokens, 0), max(input_tokens, 0))
    cached_rate = price.cached_input_per_mtok
    if cached_rate is None:
        cached_rate = price.input_per_mtok
    out = price.output_per_mtok or Decimal(0)
    total = (
        price.input_per_mtok * (input_tokens - cached) + cached_rate * cached + out * output_tokens
    )
    return _ceil(total / _MTOK)
