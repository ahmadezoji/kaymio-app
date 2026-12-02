"""Smart Discovery pipeline, shared by the Amazon and AliExpress auto-post tasks.

    pick mode -> keywords (cached AI) -> collect 100-200 candidates -> filter/dedupe/rank
    (no AI) -> shortlist -> score (stored or one batched AI call) -> top products >= min score

AI cost per run is at most one evaluation request (the keyword request happens once a
day), both capped by the daily budget. If AI is unavailable the formula ranking is used.
"""
from __future__ import annotations

import datetime as dt
import logging
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Set

from kaymio.database.meta import load_meta_json, save_meta_json
from kaymio.database.smart_discovery import load_evaluations
from kaymio.features.catalog import WebsiteCatalog
from kaymio.features.events import PromoEvent
from kaymio.features.smart_discovery.candidates import Candidate, prefilter
from kaymio.features.smart_discovery.evaluation import Evaluation, evaluate_shortlist
from kaymio.features.smart_discovery.keywords import keywords_for
from kaymio.features.smart_discovery.modes import DiscoveryMode, pick_mode
from kaymio.features.smart_discovery.settings import SmartDiscoverySettings
from kaymio.integrations.amazon.amazon_crawler import AmazonProduct

logger = logging.getLogger(__name__)

LAST_RUN_KEY = "smart_discovery:last_run:{source}"


@dataclass(frozen=True)
class DiscoveryInsight:
    """Why a product was picked; shown in the Telegram approval message."""

    score: Optional[int]  # None when AI scoring was unavailable (formula ranking)
    mode: str
    mode_label: str
    why: str = ""
    problem: str = ""
    hook: str = ""
    scores: Dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Selection:
    product: AmazonProduct
    insight: DiscoveryInsight


# Collects candidates for a list of keywords (source-specific, see candidates.py).
Collector = Callable[[Sequence[str], int], List[Candidate]]
# Turns a scored candidate into a publishable product (Amazon opens the product page).
Hydrator = Callable[[Candidate], Optional[AmazonProduct]]


def run_smart_discovery(
    source: str,
    *,
    settings: SmartDiscoverySettings,
    collect: Collector,
    hydrate: Hydrator,
    catalog: WebsiteCatalog,
    exclude_ids: Set[str],
    limit: int,
    event: Optional[PromoEvent] = None,
    extra_queries: Sequence[str] = (),
    min_rating: float = 0.0,
) -> List[Selection]:
    mode = pick_mode(settings.mode_weights, source)
    keywords = keywords_for(mode, settings=settings, event=event)
    queries = list(dict.fromkeys([*extra_queries, *keywords.for_source(source)]))
    stats: Dict[str, Any] = {
        "at": dt.datetime.utcnow().isoformat(),
        "mode": mode.key,
        "keywords": queries,
        "keyword_origin": keywords.origin,
        "pinterest_trends": len(keywords.trends),
    }

    collected = collect(queries, settings.candidate_limit)
    candidates = prefilter(
        collected,
        catalog=catalog,
        exclude_ids=exclude_ids,
        min_rating=min_rating,
        min_reviews=settings.relaxed_min_reviews,
    )
    candidates = _drop_known_losers(source, candidates, settings.min_score)
    shortlist = candidates[: settings.shortlist_size]
    stats.update(collected=len(collected), prefiltered=len(candidates), shortlisted=len(shortlist))

    evaluations = evaluate_shortlist(shortlist, mode=mode, settings=settings, event=event)
    stats.update(
        ai_evaluated=sum(1 for e in evaluations if not e.reused),
        reused=sum(1 for e in evaluations if e.reused),
        rejected=sum(1 for e in evaluations if e.rejected),
    )

    if evaluations:
        ranked = _qualified(shortlist, evaluations, settings.min_score)
        stats["qualified"] = len(ranked)
        stats["ranking"] = "ai"
    else:
        # No AI (budget reached / unavailable): fall back to the formula order.
        ranked = [(candidate, None) for candidate in shortlist]
        stats["qualified"] = len(ranked)
        stats["ranking"] = "formula"

    selections = _hydrate_top(ranked, hydrate, catalog, mode, limit)
    stats["recommended"] = [s.product.asin for s in selections]
    save_meta_json(LAST_RUN_KEY.format(source=source), stats)
    logger.info("Smart discovery (%s, %s): %d collected, %d shortlisted, %d recommended.",
                source, mode.key, len(collected), len(shortlist), len(selections))
    return selections


def last_run_stats(source: str) -> Dict[str, Any]:
    return load_meta_json(LAST_RUN_KEY.format(source=source), {}) or {}


# --------------------------------------------------------------------------- #
# Internals
# --------------------------------------------------------------------------- #
def _drop_known_losers(source: str, candidates: List[Candidate], min_score: int) -> List[Candidate]:
    """Skip products scored before that were rejected or scored too low: no second AI look."""
    stored = load_evaluations(source, [c.product_id for c in candidates])
    return [
        c for c in candidates
        if c.product_id not in stored
        or (not stored[c.product_id]["rejected"] and stored[c.product_id]["total_score"] >= min_score)
    ]


def _qualified(shortlist: Sequence[Candidate], evaluations: Sequence[Evaluation], min_score: int):
    by_id = {e.product_id: e for e in evaluations if not e.rejected and e.total_score >= min_score}
    ranked = [(c, by_id[c.product_id]) for c in shortlist if c.product_id in by_id]
    ranked.sort(key=lambda pair: pair[1].total_score, reverse=True)
    return ranked


def _hydrate_top(ranked, hydrate: Hydrator, catalog: WebsiteCatalog, mode: DiscoveryMode, limit: int) -> List[Selection]:
    selections: List[Selection] = []
    for candidate, evaluation in ranked:
        if len(selections) >= limit:
            break
        product = hydrate(candidate)
        if not product or not product.is_publishable or catalog.has_similar_title(product.title):
            continue
        selections.append(Selection(product=product, insight=_insight(mode, evaluation)))
    return selections


def _insight(mode: DiscoveryMode, evaluation: Optional[Evaluation]) -> DiscoveryInsight:
    if evaluation is None:
        return DiscoveryInsight(score=None, mode=mode.key, mode_label=mode.label)
    return DiscoveryInsight(
        score=evaluation.total_score,
        mode=mode.key,
        mode_label=mode.label,
        why=evaluation.insight.get("why", ""),
        problem=evaluation.insight.get("problem", ""),
        hook=evaluation.insight.get("hook", ""),
        scores=dict(evaluation.scores),
    )
