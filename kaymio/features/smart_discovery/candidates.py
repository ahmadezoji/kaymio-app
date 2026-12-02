"""Marketplace-neutral product candidates and their pre-filter -- no AI involved.

Each source builds ``Candidate`` objects in its own module (Amazon in
``auto_post.discovery``, AliExpress in ``auto_post.aliexpress``).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List, Optional, Set

from kaymio.features.catalog import WebsiteCatalog, title_tokens
from kaymio.integrations.amazon.amazon_crawler import AmazonListingItem, AmazonProduct, parse_price_value

# Two candidates whose titles share this much vocabulary are treated as the same product.
DUPLICATE_TITLE_OVERLAP = 0.7


@dataclass
class Candidate:
    """A product found on a marketplace, before any AI evaluation."""

    source: str  # amazon | aliexpress
    product_id: str
    title: str
    price: str
    query: str  # search query or list URL it came from
    rank: int
    list_size: int
    rating: Optional[float] = None
    review_count: Optional[int] = None
    orders: Optional[int] = None
    positive_rate: Optional[float] = None
    commission_rate: str = ""
    list_price: str = ""
    base_score: float = 0.0
    listing_item: Optional[AmazonListingItem] = None  # Amazon: needed to open the product page
    product: Optional[AmazonProduct] = None  # AliExpress: already complete from the API

    @property
    def price_value(self) -> Optional[float]:
        return parse_price_value(self.price)


# --------------------------------------------------------------------------- #
# Pre-filtering (no AI)
# --------------------------------------------------------------------------- #
def prefilter(
    candidates: Iterable[Candidate],
    *,
    catalog: WebsiteCatalog,
    exclude_ids: Set[str],
    min_rating: float = 0.0,
    min_reviews: int = 0,
) -> List[Candidate]:
    """Drop products already on the site / already suggested, weak ratings and near-duplicates.

    ``min_reviews`` is the *relaxed* floor: promising new products may pass with few reviews,
    the AI score decides later. Result is sorted by the formula score, best first.
    """
    site_ids = catalog.amazon_asins | catalog.aliexpress_ids
    kept: List[Candidate] = []
    seen_ids: Set[str] = set()
    seen_titles: List[frozenset] = []
    for candidate in sorted(candidates, key=lambda c: c.base_score, reverse=True):
        if not candidate.title or candidate.product_id in seen_ids:
            continue
        if candidate.product_id in exclude_ids or candidate.product_id in site_ids:
            continue
        if candidate.rating is not None and candidate.rating < min_rating:
            continue
        if candidate.review_count is not None and candidate.review_count < min_reviews:
            continue
        if catalog.has_similar_title(candidate.title):
            continue
        tokens = title_tokens(candidate.title)
        if _is_near_duplicate(tokens, seen_titles):
            continue
        seen_ids.add(candidate.product_id)
        seen_titles.append(tokens)
        kept.append(candidate)
    return kept


def _is_near_duplicate(tokens: frozenset, seen: List[frozenset]) -> bool:
    if len(tokens) < 2:
        return False
    return any(other and len(tokens & other) / len(tokens | other) >= DUPLICATE_TITLE_OVERLAP for other in seen)
