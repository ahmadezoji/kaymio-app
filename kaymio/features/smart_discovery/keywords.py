"""Search keywords per discovery mode: one batched AI request, cached for a day.

A single request writes Amazon and AliExpress keywords for *every* mode, so all runs
of the day (both sources, any mode) share it. Without AI the modes' built-in
keywords are used.
"""
from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from kaymio.database.meta import load_meta_json, save_meta_json
from kaymio.features.events import PromoEvent
from kaymio.features.smart_discovery.ai import ask_json
from kaymio.features.smart_discovery.modes import MODES, DiscoveryMode
from kaymio.features.smart_discovery.pinterest_trends import fetch_trending_keywords
from kaymio.features.smart_discovery.settings import (
    KEYWORD_CACHE_HOURS,
    KEYWORDS_PER_SOURCE,
    SmartDiscoverySettings,
)

logger = logging.getLogger(__name__)

CACHE_KEY = "smart_discovery:keyword_plan"


@dataclass(frozen=True)
class KeywordSet:
    mode: str
    amazon: List[str]
    aliexpress: List[str]
    origin: str  # ai | cache | fallback
    trends: List[str]

    def for_source(self, source: str) -> List[str]:
        return self.amazon if source == "amazon" else self.aliexpress


def keywords_for(
    mode: DiscoveryMode,
    *,
    settings: SmartDiscoverySettings,
    event: Optional[PromoEvent] = None,
    now: Optional[dt.datetime] = None,
) -> KeywordSet:
    plan = _cached_plan(event, now) or _generate_plan(settings, event, now)
    entry = (plan or {}).get("modes", {}).get(mode.key) if plan else None
    if not entry:
        fallback = list(mode.fallback_keywords)
        if event:
            fallback = event.aliexpress_queries[:2] + fallback
        return KeywordSet(mode.key, fallback, fallback, "fallback", [])
    return KeywordSet(
        mode=mode.key,
        amazon=_clean(entry.get("amazon")) or list(mode.fallback_keywords),
        aliexpress=_clean(entry.get("aliexpress")) or list(mode.fallback_keywords),
        origin=plan.get("origin", "cache"),
        trends=list(plan.get("trends") or []),
    )


def _cached_plan(event: Optional[PromoEvent], now: Optional[dt.datetime]) -> Optional[Dict[str, Any]]:
    plan = load_meta_json(CACHE_KEY)
    if not isinstance(plan, dict):
        return None
    try:
        created = dt.datetime.fromisoformat(plan["created_at"])
    except (KeyError, ValueError):
        return None
    fresh = (now or dt.datetime.utcnow()) - created < dt.timedelta(hours=KEYWORD_CACHE_HOURS)
    same_event = plan.get("event") == (event.name if event else "")
    if not (fresh and same_event):
        return None
    return {**plan, "origin": "cache"}


def _generate_plan(
    settings: SmartDiscoverySettings,
    event: Optional[PromoEvent],
    now: Optional[dt.datetime],
) -> Optional[Dict[str, Any]]:
    trends = fetch_trending_keywords() if settings.use_pinterest_trends else []
    modes_text = "\n".join(f'- "{mode.key}": {mode.brief}' for mode in MODES)
    context = []
    if event:
        context.append(f"Active shopping event: {event.name} (use it for the seasonal mode).")
    if trends:
        context.append("Growing Pinterest searches: " + ", ".join(trends[:15]))
    prompt = (
        f"Write {KEYWORDS_PER_SOURCE} short marketplace search queries (2-4 words) per mode and per "
        "marketplace, for an affiliate shop that posts surprising, useful, shareable products.\n"
        f"Modes:\n{modes_text}\n"
        + ("\n".join(context) + "\n" if context else "")
        + 'Reply with JSON only: {"<mode key>": {"amazon": [...], "aliexpress": [...]}, ...}. '
        "Amazon queries are specific product searches; AliExpress queries are simple English keywords."
    )
    data = ask_json(
        "keywords",
        "You are a product scout for an Instagram affiliate shop. You answer with compact JSON only.",
        prompt,
        settings=settings,
        max_output_tokens=700,
    )
    if not isinstance(data, dict):
        return None
    plan = {
        "created_at": (now or dt.datetime.utcnow()).isoformat(),
        "event": event.name if event else "",
        "trends": trends,
        "modes": {
            mode.key: {"amazon": _clean((data.get(mode.key) or {}).get("amazon")),
                       "aliexpress": _clean((data.get(mode.key) or {}).get("aliexpress"))}
            for mode in MODES
            if isinstance(data.get(mode.key), dict)
        },
    }
    save_meta_json(CACHE_KEY, plan)
    logger.info("Smart discovery: generated keywords for %d modes (trends: %d).", len(plan["modes"]), len(trends))
    return {**plan, "origin": "ai"}


def _clean(values: Any) -> List[str]:
    if not isinstance(values, list):
        return []
    cleaned = [str(value).strip()[:60] for value in values if str(value).strip()]
    return list(dict.fromkeys(cleaned))[:KEYWORDS_PER_SOURCE]
