"""Short, shareable AliExpress affiliate links.

Product search returns ``promotion_link`` values that can be ~1,000 characters long,
which break when a message is length-limited (Instagram DMs). ``link.generate``
returns a short ``s.click.aliexpress.com/e/...`` link with the same tracking id.
"""
from __future__ import annotations

import logging
from typing import Dict, Optional

from .api import AliExpressClient, get_aliexpress_client

logger = logging.getLogger(__name__)

# Links longer than this are replaced by a short link.
MAX_SHAREABLE_LINK_CHARS = 300
# product id -> short link; only successes are cached (a failure is retried next time).
_short_links: Dict[str, str] = {}


def item_url(product_id: str) -> str:
    return f"https://www.aliexpress.com/item/{product_id}.html"


def shareable_affiliate_link(link: str, product_id: str, *, client: Optional[AliExpressClient] = None) -> str:
    """``link`` if it is already short, else a short affiliate link (``link`` again if that fails)."""
    if len(link or "") <= MAX_SHAREABLE_LINK_CHARS or not str(product_id).isdigit():
        return link
    product_id = str(product_id)
    if product_id not in _short_links:
        try:
            _short_links[product_id] = (client or get_aliexpress_client()).generate_affiliate_link(item_url(product_id))
        except Exception as exc:  # API or network error: never break a reply or a proposal
            logger.warning("Could not shorten AliExpress link for %s: %s", product_id, exc)
            return link
    return _short_links[product_id]
