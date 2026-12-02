"""Persistence for Smart Discovery: product evaluations and AI usage/cost tracking."""
from __future__ import annotations

import datetime as dt
import json
from collections import Counter
from typing import Any, Dict, Iterable, List

from sqlalchemy import func

from .db import session_scope
from .models import AiUsageLog, ProductEvaluation


# --------------------------------------------------------------------------- #
# AI usage
# --------------------------------------------------------------------------- #
def record_ai_usage(*, feature: str, model: str, input_tokens: int, output_tokens: int, cost_usd: float) -> None:
    with session_scope() as session:
        session.add(AiUsageLog(
            feature=feature,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            estimated_cost_usd=cost_usd,
        ))


def ai_usage_since(since: dt.datetime, feature_prefix: str = "") -> Dict[str, Any]:
    """Request count, tokens and estimated cost since ``since`` (UTC), optionally per feature prefix."""
    with session_scope() as session:
        query = session.query(
            func.count(AiUsageLog.id),
            func.coalesce(func.sum(AiUsageLog.input_tokens), 0),
            func.coalesce(func.sum(AiUsageLog.output_tokens), 0),
            func.coalesce(func.sum(AiUsageLog.estimated_cost_usd), 0.0),
        ).filter(AiUsageLog.created_at >= since)
        if feature_prefix:
            query = query.filter(AiUsageLog.feature.like(f"{feature_prefix}%"))
        requests, input_tokens, output_tokens, cost = query.one()
    return {
        "requests": int(requests),
        "input_tokens": int(input_tokens),
        "output_tokens": int(output_tokens),
        "cost_usd": round(float(cost), 6),
    }


# --------------------------------------------------------------------------- #
# Product evaluations
# --------------------------------------------------------------------------- #
def _evaluation_to_dict(row: ProductEvaluation) -> Dict[str, Any]:
    return {
        "source": row.source,
        "product_id": row.product_id,
        "title": row.title,
        "mode": row.mode,
        "total_score": row.total_score,
        "scores": json.loads(row.scores or "{}"),
        "insight": json.loads(row.insight or "{}"),
        "rejected": bool(row.rejected),
        "reject_reason": row.reject_reason or "",
        "model": row.model,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def load_evaluations(source: str, product_ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """Stored evaluations for these products, keyed by product id."""
    ids = list({str(pid) for pid in product_ids})
    if not ids:
        return {}
    with session_scope() as session:
        rows = (
            session.query(ProductEvaluation)
            .filter(ProductEvaluation.source == source, ProductEvaluation.product_id.in_(ids))
            .all()
        )
        return {row.product_id: _evaluation_to_dict(row) for row in rows}


def save_evaluations(evaluations: Iterable[Dict[str, Any]]) -> None:
    """Insert or replace evaluations (unique per source + product id)."""
    with session_scope() as session:
        for data in evaluations:
            row = (
                session.query(ProductEvaluation)
                .filter_by(source=data["source"], product_id=str(data["product_id"]))
                .one_or_none()
            ) or ProductEvaluation(source=data["source"], product_id=str(data["product_id"]))
            row.title = data.get("title")
            row.mode = data.get("mode", "")
            row.total_score = int(data.get("total_score") or 0)
            row.scores = json.dumps(data.get("scores") or {})
            row.insight = json.dumps(data.get("insight") or {})
            row.rejected = bool(data.get("rejected"))
            row.reject_reason = data.get("reject_reason") or None
            row.model = data.get("model")
            session.add(row)


def evaluation_stats(since: dt.datetime) -> Dict[str, Any]:
    """Counts of evaluated / rejected products and the most common rejection reasons."""
    with session_scope() as session:
        rows = session.query(ProductEvaluation).filter(ProductEvaluation.created_at >= since).all()
        reasons = Counter((row.reject_reason or "").strip().lower()[:60] for row in rows if row.rejected)
        return {
            "evaluated": len(rows),
            "rejected": sum(1 for row in rows if row.rejected),
            "top_reject_reasons": [{"reason": reason, "count": count} for reason, count in reasons.most_common(5)
                                   if reason],
        }


def recent_evaluations(limit: int = 30) -> List[Dict[str, Any]]:
    with session_scope() as session:
        rows = (
            session.query(ProductEvaluation)
            .order_by(ProductEvaluation.created_at.desc())
            .limit(limit)
            .all()
        )
        return [_evaluation_to_dict(row) for row in rows]
