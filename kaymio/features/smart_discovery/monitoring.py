"""Numbers for the Automation page: AI usage/cost, last runs, rejections and approval decisions."""
from __future__ import annotations

import datetime as dt
from collections import Counter
from typing import Any, Dict

from kaymio.database.auto_post import list_candidates
from kaymio.database.smart_discovery import ai_usage_since, evaluation_stats, recent_evaluations
from kaymio.features.smart_discovery.ai import FEATURE_PREFIX, budget_left_usd
from kaymio.features.smart_discovery.engine import last_run_stats
from kaymio.features.smart_discovery.modes import MODES
from kaymio.features.smart_discovery.settings import SOURCES, load_settings

DECISION_SAMPLE = 200


def dashboard() -> Dict[str, Any]:
    settings = load_settings()
    now = dt.datetime.utcnow()
    midnight = dt.datetime.combine(now.date(), dt.time.min)
    return {
        "settings": settings.to_dict(),
        "modes": [{"key": mode.key, "label": mode.label, "brief": mode.brief} for mode in MODES],
        "usage": {
            "today": ai_usage_since(midnight, FEATURE_PREFIX),
            "last_30_days": ai_usage_since(now - dt.timedelta(days=30), FEATURE_PREFIX),
            "budget_left_today_usd": round(budget_left_usd(settings), 4),
        },
        "last_runs": {source: last_run_stats(source) for source in SOURCES},
        "evaluations_7d": evaluation_stats(now - dt.timedelta(days=7)),
        "decisions": _decisions(),
        "recent_evaluations": recent_evaluations(limit=20),
    }


def _decisions() -> Dict[str, int]:
    """Telegram outcomes of Smart Discovery suggestions (approved/published, cancelled, expired...)."""
    statuses = Counter(
        candidate["status"]
        for candidate in list_candidates(limit=DECISION_SAMPLE)
        if (candidate.get("content") or {}).get("discovery")
    )
    return dict(statuses)
