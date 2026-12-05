"""History of products published as scheduled Instagram stories."""
from __future__ import annotations

import datetime as dt
from typing import Any, Dict, Iterable, List

from sqlalchemy import func

from .db import session_scope
from .models import StoryPublishLog


def record_story_publish(
    *,
    product_id: str,
    store: str = "",
    title: str = "",
    image_url: str = "",
    product_url: str = "",
    price: str = "",
    media_id: str = "",
    trigger: str = "",
) -> None:
    with session_scope() as session:
        session.add(StoryPublishLog(
            product_id=product_id[:64],
            store=store[:16] or None,
            title=title or None,
            image_url=image_url or None,
            product_url=product_url or None,
            price=price[:32] or None,
            media_id=media_id[:191] or None,
            trigger=trigger[:16] or None,
        ))


def last_published_at(product_ids: Iterable[str]) -> Dict[str, dt.datetime]:
    """Most recent story time (UTC) for each of ``product_ids`` that was ever posted."""
    ids = list({str(pid) for pid in product_ids if pid})
    if not ids:
        return {}
    result: Dict[str, dt.datetime] = {}
    with session_scope() as session:
        for start in range(0, len(ids), 500):
            rows = (
                session.query(StoryPublishLog.product_id, func.max(StoryPublishLog.published_at))
                .filter(StoryPublishLog.product_id.in_(ids[start:start + 500]))
                .group_by(StoryPublishLog.product_id)
                .all()
            )
            result.update({product_id: when for product_id, when in rows})
    return result


def list_recent_story_publishes(limit: int = 50) -> List[Dict[str, Any]]:
    with session_scope() as session:
        rows = (
            session.query(StoryPublishLog)
            .order_by(StoryPublishLog.published_at.desc())
            .limit(max(1, min(int(limit), 500)))
            .all()
        )
        return [
            {
                "product_id": row.product_id,
                "store": row.store or "",
                "title": row.title or "",
                "image_url": row.image_url or "",
                "product_url": row.product_url or "",
                "price": row.price or "",
                "media_id": row.media_id or "",
                "trigger": row.trigger or "",
                "published_at": row.published_at.isoformat() + "Z" if row.published_at else None,
            }
            for row in rows
        ]
