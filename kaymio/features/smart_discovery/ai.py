"""Budgeted AI calls for Smart Discovery: every request is costed, logged and capped per day."""
from __future__ import annotations

import datetime as dt
import logging
from typing import Any, Optional

from kaymio.database.smart_discovery import ai_usage_since, record_ai_usage
from kaymio.features.smart_discovery.settings import (
    PRICE_PER_M_INPUT,
    PRICE_PER_M_OUTPUT,
    SmartDiscoverySettings,
)
from kaymio.utils.openai_helper import generate_json_with_usage

logger = logging.getLogger(__name__)

FEATURE_PREFIX = "smart_discovery"


def estimate_cost(input_tokens: int, output_tokens: int) -> float:
    return (input_tokens * PRICE_PER_M_INPUT + output_tokens * PRICE_PER_M_OUTPUT) / 1_000_000


def spent_today_usd() -> float:
    midnight = dt.datetime.combine(dt.datetime.utcnow().date(), dt.time.min)
    return ai_usage_since(midnight, FEATURE_PREFIX)["cost_usd"]


def budget_left_usd(settings: SmartDiscoverySettings) -> float:
    return max(0.0, settings.daily_budget_usd - spent_today_usd())


def ask_json(
    task: str,
    system_prompt: str,
    user_prompt: str,
    *,
    settings: SmartDiscoverySettings,
    max_output_tokens: int,
) -> Optional[Any]:
    """Run one JSON request unless today's budget is used up. Returns parsed JSON or None."""
    if budget_left_usd(settings) <= 0:
        logger.warning("Smart discovery: daily AI budget ($%.2f) reached; skipping %s.",
                       settings.daily_budget_usd, task)
        return None
    data, input_tokens, output_tokens = generate_json_with_usage(
        system_prompt,
        user_prompt,
        model=settings.ai_model,
        max_output_tokens=max_output_tokens,
    )
    if input_tokens or output_tokens:
        record_ai_usage(
            feature=f"{FEATURE_PREFIX}.{task}",
            model=settings.ai_model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=estimate_cost(input_tokens, output_tokens),
        )
    return data
