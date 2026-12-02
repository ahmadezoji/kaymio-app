"""Smart Discovery engine settings shared by its scheduled tasks (one per marketplace).

Each task has its own on/off, schedule and filters on the Automation page; these are
the engine knobs: mode weights, scoring, candidate limits and the AI model/budget.
"""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from typing import Any, Dict

from kaymio.config import TRUTHY_VALUES
from kaymio.database.meta import delete_meta, load_meta_json, save_meta_json
from kaymio.features.smart_discovery.modes import MODES_BY_KEY, default_weights

SETTINGS_KEY = "smart_discovery:settings"
SOURCES = ("amazon", "aliexpress")


def _env_bool(name: str, default: str) -> bool:
    return os.getenv(name, default).lower() in TRUTHY_VALUES


@dataclass
class SmartDiscoverySettings:
    mode_weights: Dict[str, int] = field(default_factory=default_weights)
    min_score: int = field(default_factory=lambda: int(os.getenv("SMART_DISCOVERY_MIN_SCORE", "80")))
    candidate_limit: int = field(default_factory=lambda: int(os.getenv("SMART_DISCOVERY_CANDIDATE_LIMIT", "120")))
    shortlist_size: int = field(default_factory=lambda: int(os.getenv("SMART_DISCOVERY_SHORTLIST_SIZE", "12")))
    # Promising new products may have few reviews yet; the AI score decides.
    relaxed_min_reviews: int = field(default_factory=lambda: int(os.getenv("SMART_DISCOVERY_RELAXED_MIN_REVIEWS", "20")))
    ai_model: str = field(
        default_factory=lambda: os.getenv("SMART_DISCOVERY_AI_MODEL") or os.getenv("OPENAI_TEXT_MODEL") or "gpt-4o-mini"
    )
    daily_budget_usd: float = field(default_factory=lambda: float(os.getenv("SMART_DISCOVERY_DAILY_BUDGET_USD", "0.05")))
    use_pinterest_trends: bool = field(default_factory=lambda: _env_bool("SMART_DISCOVERY_PINTEREST_TRENDS", "1"))

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# Deployment-level knobs (not edited in the UI).
KEYWORD_CACHE_HOURS = int(os.getenv("SMART_DISCOVERY_KEYWORD_CACHE_HOURS", "24"))
KEYWORDS_PER_SOURCE = int(os.getenv("SMART_DISCOVERY_KEYWORDS_PER_SOURCE", "4"))
# USD per 1M tokens for cost estimates (defaults: gpt-4o-mini).
PRICE_PER_M_INPUT = float(os.getenv("SMART_DISCOVERY_PRICE_PER_M_INPUT", "0.15"))
PRICE_PER_M_OUTPUT = float(os.getenv("SMART_DISCOVERY_PRICE_PER_M_OUTPUT", "0.60"))

LIMITS = {
    "min_score": (0, 100),
    "candidate_limit": (20, 300),
    "shortlist_size": (3, 30),
    "relaxed_min_reviews": (0, 10000),
}


def load_settings() -> SmartDiscoverySettings:
    settings = SmartDiscoverySettings()
    saved = load_meta_json(SETTINGS_KEY, {}) or {}
    try:
        return _apply(settings, saved)
    except ValueError:
        return settings  # a bad saved value must never break discovery


def save_settings(payload: Dict[str, Any]) -> SmartDiscoverySettings:
    """Validate a UI payload on top of the current settings and persist it. Raises ValueError."""
    settings = _apply(load_settings(), payload)
    save_meta_json(SETTINGS_KEY, settings.to_dict())
    return settings


def reset_settings() -> SmartDiscoverySettings:
    delete_meta(SETTINGS_KEY)
    return SmartDiscoverySettings()


def _apply(settings: SmartDiscoverySettings, payload: Dict[str, Any]) -> SmartDiscoverySettings:
    if "use_pinterest_trends" in payload:
        settings.use_pinterest_trends = bool(payload["use_pinterest_trends"])
    for key, (low, high) in LIMITS.items():
        if key in payload:
            setattr(settings, key, _bounded_int(payload[key], low, high, key))
    if "daily_budget_usd" in payload:
        try:
            budget = float(payload["daily_budget_usd"])
        except (TypeError, ValueError):
            raise ValueError("Daily AI budget must be a number.") from None
        if not 0 <= budget <= 10:
            raise ValueError("Daily AI budget must be between 0 and 10 USD.")
        settings.daily_budget_usd = budget
    if "ai_model" in payload:
        model = str(payload["ai_model"] or "").strip()
        if not model:
            raise ValueError("AI model is required.")
        settings.ai_model = model[:64]
    if "mode_weights" in payload:
        weights = dict(settings.mode_weights)
        for key, value in (payload["mode_weights"] or {}).items():
            if key in MODES_BY_KEY:
                weights[key] = _bounded_int(value, 0, 100, f"{key} weight")
        if sum(weights.values()) <= 0:
            raise ValueError("At least one discovery mode needs a weight above 0.")
        settings.mode_weights = weights
    return settings


def _bounded_int(value: Any, low: int, high: int, label: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label.replace('_', ' ').capitalize()} must be a whole number.") from None
    if not low <= number <= high:
        raise ValueError(f"{label.replace('_', ' ').capitalize()} must be between {low} and {high}.")
    return number
