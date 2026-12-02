"""JSON values in the generic ``app_meta`` key/value table (settings, small caches, run stats)."""
from __future__ import annotations

import json
from typing import Any

from .db import session_scope
from .models import AppMeta


def load_meta_json(key: str, default: Any = None) -> Any:
    with session_scope() as session:
        row = session.get(AppMeta, key)
        if row is None or not row.value:
            return default
        try:
            return json.loads(row.value)
        except json.JSONDecodeError:
            return default


def save_meta_json(key: str, value: Any) -> None:
    with session_scope() as session:
        row = session.get(AppMeta, key)
        if row is None:
            session.add(AppMeta(key=key, value=json.dumps(value)))
        else:
            row.value = json.dumps(value)


def delete_meta(key: str) -> bool:
    with session_scope() as session:
        return session.query(AppMeta).filter_by(key=key).delete() > 0
