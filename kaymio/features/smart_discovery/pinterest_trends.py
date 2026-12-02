"""Trending shopping keywords from Pinterest, used to steer marketplace searches.

Uses the existing Pinterest connection. The trends endpoint needs a scope/access
level the app may not have; any failure simply returns no trends.
"""
from __future__ import annotations

import logging
import os
from typing import List

import requests

from kaymio.integrations.pintrest.pinterest_helper import _load_pinterest_access_token

logger = logging.getLogger(__name__)

TRENDS_URL = "https://api.pinterest.com/v5/trends/keywords/{region}/top/{trend_type}"
REGION = os.getenv("SMART_DISCOVERY_PINTEREST_REGION", "US")
TREND_TYPE = os.getenv("SMART_DISCOVERY_PINTEREST_TREND_TYPE", "growing")


def fetch_trending_keywords(limit: int = 15) -> List[str]:
    """Top growing Pinterest keywords, or [] when not available."""
    token = _load_pinterest_access_token()
    if not token:
        return []
    try:
        response = requests.get(
            TRENDS_URL.format(region=REGION, trend_type=TREND_TYPE),
            params={"limit": limit},
            headers={"Authorization": f"Bearer {token}"},
            timeout=15,
        )
    except requests.RequestException as exc:
        logger.info("Pinterest trends unavailable: %s", exc)
        return []
    if response.status_code != 200:
        logger.info("Pinterest trends unavailable (%s); continuing without them.", response.status_code)
        return []
    try:
        trends = response.json().get("trends") or []
    except ValueError:
        return []
    return [str(item.get("keyword")).strip() for item in trends if isinstance(item, dict) and item.get("keyword")][:limit]
