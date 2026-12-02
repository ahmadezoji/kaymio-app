"""100-point Product Intelligence score.

Objective criteria come from marketplace data (no AI):
    trending demand 15 · price attractiveness 10 · customer satisfaction 5
Subjective criteria come from ONE batched AI request for the whole shortlist:
    WOW/uniqueness 25 · practical usefulness 25 · visual/social potential 20
The AI can also reject ordinary, unsafe or misleading products. Every result is
stored, so a product is never sent to the AI twice.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from kaymio.database.smart_discovery import load_evaluations, save_evaluations
from kaymio.features.events import PromoEvent
from kaymio.features.smart_discovery.ai import ask_json
from kaymio.features.smart_discovery.candidates import Candidate
from kaymio.features.smart_discovery.modes import DiscoveryMode
from kaymio.features.smart_discovery.settings import SmartDiscoverySettings
from kaymio.integrations.amazon.amazon_crawler import parse_price_value

logger = logging.getLogger(__name__)

AI_CRITERIA = {"wow": 25, "useful": 25, "visual": 20}
FORMULA_CRITERIA = {"trending": 15, "price": 10, "satisfaction": 5}


@dataclass
class Evaluation:
    source: str
    product_id: str
    title: str
    mode: str
    scores: Dict[str, int]
    insight: Dict[str, str] = field(default_factory=dict)  # why / problem / hook
    rejected: bool = False
    reject_reason: str = ""
    model: str = ""
    reused: bool = False  # loaded from storage instead of a new AI request

    @property
    def total_score(self) -> int:
        return sum(self.scores.values())

    def to_record(self) -> Dict[str, Any]:
        return {
            "source": self.source,
            "product_id": self.product_id,
            "title": self.title,
            "mode": self.mode,
            "total_score": self.total_score,
            "scores": self.scores,
            "insight": self.insight,
            "rejected": self.rejected,
            "reject_reason": self.reject_reason,
            "model": self.model,
        }


def evaluate_shortlist(
    shortlist: Sequence[Candidate],
    *,
    mode: DiscoveryMode,
    settings: SmartDiscoverySettings,
    event: Optional[PromoEvent] = None,
) -> List[Evaluation]:
    """Scores for every shortlisted candidate (stored ones reused, the rest in one AI call).

    Candidates the AI couldn't score (no budget, bad answer) are left out.
    """
    if not shortlist:
        return []
    source = shortlist[0].source
    stored = load_evaluations(source, [c.product_id for c in shortlist])
    results: List[Evaluation] = []
    fresh: List[Candidate] = []
    for candidate in shortlist:
        record = stored.get(candidate.product_id)
        if record:
            results.append(Evaluation(
                source=source, product_id=candidate.product_id, title=candidate.title, mode=record["mode"],
                scores=record["scores"], insight=record["insight"], rejected=record["rejected"],
                reject_reason=record["reject_reason"], model=record.get("model") or "", reused=True,
            ))
        else:
            fresh.append(candidate)

    new_evaluations = _ai_evaluate(fresh, mode=mode, settings=settings, event=event)
    if new_evaluations:
        save_evaluations(evaluation.to_record() for evaluation in new_evaluations)
    return results + new_evaluations


# --------------------------------------------------------------------------- #
# Formula criteria (30 points)
# --------------------------------------------------------------------------- #
def formula_scores(candidate: Candidate) -> Dict[str, int]:
    return {
        "trending": _trending_points(candidate),
        "price": _price_points(candidate),
        "satisfaction": _satisfaction_points(candidate),
    }


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


def _trending_points(candidate: Candidate) -> int:
    if candidate.source == "aliexpress":
        demand = _clamp(math.log10((candidate.orders or 0) + 1) / 5)
    else:
        rank = _clamp(1 - (candidate.rank - 1) / max(candidate.list_size, 1))
        reviews = _clamp(math.log10((candidate.review_count or 0) + 1) / 4)
        demand = 0.6 * rank + 0.4 * reviews
    return round(demand * FORMULA_CRITERIA["trending"])


def _price_points(candidate: Candidate) -> int:
    price = candidate.price_value
    if not price:
        return 0
    if 10 <= price <= 60:
        points = 8  # impulse-buy sweet spot for social media
    elif 5 <= price < 10 or 60 < price <= 120:
        points = 5
    else:
        points = 2
    original = parse_price_value(candidate.list_price)
    if original and original > price and (1 - price / original) >= 0.2:
        points += 2
    return min(points, FORMULA_CRITERIA["price"])


def _satisfaction_points(candidate: Candidate) -> int:
    if candidate.rating is not None:
        share = _clamp((candidate.rating - 3.5) / 1.5)
    elif candidate.positive_rate is not None:
        share = _clamp((candidate.positive_rate - 85) / 15)
    else:
        share = 0.4
    return round(share * FORMULA_CRITERIA["satisfaction"])


# --------------------------------------------------------------------------- #
# AI criteria (70 points) -- one request for the whole shortlist
# --------------------------------------------------------------------------- #
def _describe(index: int, candidate: Candidate) -> str:
    facts = [candidate.price or "price ?"]
    if candidate.rating is not None:
        facts.append(f"{candidate.rating}★ {candidate.review_count or 0} reviews")
    if candidate.orders is not None:
        facts.append(f"{candidate.orders} orders")
    return f"{index}. {candidate.title[:120]} | " + " | ".join(facts)


def _ai_evaluate(
    candidates: Sequence[Candidate],
    *,
    mode: DiscoveryMode,
    settings: SmartDiscoverySettings,
    event: Optional[PromoEvent],
) -> List[Evaluation]:
    if not candidates:
        return []
    occasion = f" The active shopping event is {event.name}." if event else ""
    prompt = (
        f"Discovery goal: {mode.brief}.{occasion}\n"
        "Score each product for an Instagram affiliate shop:\n"
        f"wow 0-{AI_CRITERIA['wow']} (surprising, unique), useful 0-{AI_CRITERIA['useful']} "
        f"(solves a real problem), visual 0-{AI_CRITERIA['visual']} (looks great in a photo/reel).\n"
        'Set "reject" to a short reason for ordinary commodities, unsafe, adult, medical-claim or '
        'misleading products, else "". For good products add "why" (max 15 words), "problem" '
        '(what it solves, max 12 words) and "hook" (a scroll-stopping social media hook, max 12 words).\n'
        'Reply with a JSON array only: [{"i":0,"wow":0,"useful":0,"visual":0,"reject":"","why":"",'
        '"problem":"","hook":""}, ...]\n'
        + "\n".join(_describe(index, candidate) for index, candidate in enumerate(candidates))
    )
    data = ask_json(
        "evaluation",
        "You are a demanding product curator. You only love products people would share. JSON only.",
        prompt,
        settings=settings,
        max_output_tokens=110 * len(candidates) + 100,
    )
    if not isinstance(data, list):
        logger.warning("Smart discovery: AI evaluation unavailable for %d candidates.", len(candidates))
        return []

    evaluations: List[Evaluation] = []
    for entry in data:
        candidate = _candidate_at(candidates, entry)
        if candidate is None:
            continue
        scores = {key: _points(entry.get(key), limit) for key, limit in AI_CRITERIA.items()}
        scores.update(formula_scores(candidate))
        reject = str(entry.get("reject") or "").strip()
        evaluations.append(Evaluation(
            source=candidate.source,
            product_id=candidate.product_id,
            title=candidate.title,
            mode=mode.key,
            scores=scores,
            insight={key: str(entry.get(key) or "").strip()[:160] for key in ("why", "problem", "hook")},
            rejected=bool(reject),
            reject_reason=reject[:200],
            model=settings.ai_model,
        ))
    return evaluations


def _candidate_at(candidates: Sequence[Candidate], entry: Any) -> Optional[Candidate]:
    if not isinstance(entry, dict):
        return None
    try:
        index = int(entry.get("i"))
    except (TypeError, ValueError):
        return None
    return candidates[index] if 0 <= index < len(candidates) else None


def _points(value: Any, limit: int) -> int:
    try:
        return max(0, min(limit, int(round(float(value)))))
    except (TypeError, ValueError):
        return 0
