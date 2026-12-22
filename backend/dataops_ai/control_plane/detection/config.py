"""Detector configuration, loaded from the database (never constants)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta


@dataclass(frozen=True)
class RuleConfig:
    severity: str
    enabled: bool = True
    auto_resolve_on_clear: bool = False


@dataclass(frozen=True)
class DetectorConfig:
    rules: dict[str, RuleConfig] = field(default_factory=dict)
    max_poll_age: timedelta = timedelta(0)
    run_age_limit: timedelta = timedelta(0)

    def rule(self, rule_type: str) -> RuleConfig | None:
        """The enabled rule config, or None (absent rows behave as disabled)."""
        cfg = self.rules.get(rule_type)
        return cfg if cfg is not None and cfg.enabled else None
