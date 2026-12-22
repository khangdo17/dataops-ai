"""Stable refusal codes for the live path (docs/PHASE4_CONTRACT.md section 2)."""

from __future__ import annotations


class BudgetError(Exception):
    code = "BUDGET_ERROR"

    def __init__(self, detail: str = "") -> None:
        super().__init__(detail or self.code)
        self.detail = detail or self.code


class LiveDisabled(BudgetError):
    code = "LIVE_DISABLED"


class NoApiKey(BudgetError):
    code = "NO_API_KEY"


class NoPrice(BudgetError):
    code = "NO_PRICE"


class BudgetExhausted(BudgetError):
    code = "BUDGET_EXHAUSTED"


class AdmissionRejected(BudgetError):
    code = "ADMISSION_REJECTED"
