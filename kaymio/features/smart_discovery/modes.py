"""Discovery modes: what kind of product a run looks for.

Each run picks one mode by weight. The pick is deterministic per day and source, so
re-running on the same day reuses the same mode (and its cached keywords).
"""
from __future__ import annotations

import datetime as dt
import hashlib
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple


@dataclass(frozen=True)
class DiscoveryMode:
    key: str
    label: str
    brief: str  # what the AI should look for; also shown in Telegram
    default_weight: int
    fallback_keywords: Tuple[str, ...]  # used when AI keywords are unavailable


MODES: List[DiscoveryMode] = [
    DiscoveryMode(
        key="unexpected",
        label="Unexpected inventions",
        brief="clever, surprising inventions people have never seen and instantly want to share",
        default_weight=30,
        fallback_keywords=("clever gadgets", "unique inventions", "cool gadgets for home", "innovative kitchen tools"),
    ),
    DiscoveryMode(
        key="problem_solver",
        label="Everyday problem solvers",
        brief="products that fix an annoying everyday problem in a simple, satisfying way",
        default_weight=30,
        fallback_keywords=("space saving organizer", "cleaning gadgets", "cable management", "car organizer"),
    ),
    DiscoveryMode(
        key="trending",
        label="Trending and viral",
        brief="products currently trending on social media ('TikTok made me buy it' style)",
        default_weight=20,
        fallback_keywords=("viral gadgets", "tiktok made me buy it", "trending home decor", "viral beauty tools"),
    ),
    DiscoveryMode(
        key="seasonal",
        label="Seasonal and event-based",
        brief="products that fit the current season, holidays or the active shopping event",
        default_weight=15,
        fallback_keywords=("gift ideas", "seasonal decor", "holiday gifts", "outdoor gear"),
    ),
    DiscoveryMode(
        key="experimental",
        label="Experimental discoveries",
        brief="unusual niche products from categories the store has not covered yet",
        default_weight=5,
        fallback_keywords=("unusual gifts", "niche hobby tools", "weird useful gadgets"),
    ),
]
MODES_BY_KEY: Dict[str, DiscoveryMode] = {mode.key: mode for mode in MODES}


def default_weights() -> Dict[str, int]:
    return {mode.key: mode.default_weight for mode in MODES}


def get_mode(key: str) -> DiscoveryMode:
    return MODES_BY_KEY.get(key, MODES[0])


def pick_mode(weights: Dict[str, int], source: str, today: Optional[dt.date] = None) -> DiscoveryMode:
    """Weighted pick that is stable for a given day + source (different sources may differ)."""
    active = [(mode, max(0, int(weights.get(mode.key, 0)))) for mode in MODES]
    total = sum(weight for _, weight in active)
    if total <= 0:
        return MODES[0]
    seed = f"{(today or dt.date.today()).isoformat()}:{source}".encode()
    point = int(hashlib.sha256(seed).hexdigest(), 16) % total
    for mode, weight in active:
        if point < weight:
            return mode
        point -= weight
    return MODES[-1]
