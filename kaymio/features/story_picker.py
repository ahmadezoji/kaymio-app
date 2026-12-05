"""Choose which kaymio.com products the scheduled Instagram story task publishes.

The admin sets the filters on the Automation page (stores, price range,
categories, rating, recently-posted window, ...). Eligible products are
ranked so that never-posted products come first, then the ones posted
longest ago, which keeps the same products from coming back every day.
"""
from __future__ import annotations

import datetime as dt
import logging
import random
import re
import threading
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from kaymio.database.story_history import last_published_at
from kaymio.integrations.aliexpress.links import shareable_affiliate_link
from kaymio.integrations.amazon.amazon_api import with_current_store_tag
from kaymio.tasks.scheduler import OptionField
from kaymio.wordpress.wordpress_api_helper import (
    ALIEXPRESS_MATCH_TOKENS,
    AMAZON_MATCH_TOKENS,
    list_product_categories_fresh,
    list_published_products,
)

logger = logging.getLogger(__name__)

STORE_AMAZON, STORE_ALIEXPRESS, STORE_OTHER = "amazon", "aliexpress", "other"
STORE_CHOICES: Tuple[Tuple[str, str], ...] = (
    (STORE_AMAZON, "Amazon"),
    (STORE_ALIEXPRESS, "AliExpress"),
    (STORE_OTHER, "Other links"),
)
ALIEXPRESS_ITEM_ID_RE = re.compile(r"/item/(\d+)")
CATEGORY_CACHE_SECONDS = 600

_category_cache: Dict[str, Any] = {"at": 0.0, "items": []}
_category_lock = threading.Lock()


# --------------------------------------------------------------------------- #
# Product fields
# --------------------------------------------------------------------------- #
def _contains_any(value: Any, tokens: Sequence[str]) -> bool:
    text = str(value or "").casefold()
    return bool(text) and any(token.casefold() in text for token in tokens)


def product_store(product: Dict[str, Any]) -> str:
    link = product.get("external_url")
    if _contains_any(link, AMAZON_MATCH_TOKENS):
        return STORE_AMAZON
    if _contains_any(link, ALIEXPRESS_MATCH_TOKENS):
        return STORE_ALIEXPRESS
    return STORE_OTHER


def product_price(product: Dict[str, Any]) -> Optional[float]:
    for key in ("price", "sale_price", "regular_price"):
        try:
            value = float(str(product.get(key) or "").strip())
        except ValueError:
            continue
        if value > 0:
            return value
    return None


def product_image(product: Dict[str, Any]) -> str:
    images = product.get("images") or []
    if images and isinstance(images[0], dict):
        return str(images[0].get("src") or "")
    return ""


def product_key(product: Dict[str, Any]) -> str:
    return f"wc:{product.get('id')}"


def _product_category_ids(product: Dict[str, Any]) -> Set[str]:
    return {str(c.get("id")) for c in product.get("categories") or [] if isinstance(c, dict) and c.get("id")}


# --------------------------------------------------------------------------- #
# Categories
# --------------------------------------------------------------------------- #
def load_categories(force: bool = False) -> List[Dict[str, Any]]:
    with _category_lock:
        fresh = time.time() - _category_cache["at"] < CATEGORY_CACHE_SECONDS
        if fresh and _category_cache["items"] and not force:
            return _category_cache["items"]
    result = list_product_categories_fresh()
    if result.get("error"):
        logger.warning("Story filters: %s", result["error"])
    items = [c for c in result.get("items") or [] if isinstance(c, dict) and c.get("id")]
    if items:
        with _category_lock:
            _category_cache.update(at=time.time(), items=items)
    return items or _category_cache["items"]


def category_choices() -> List[Dict[str, str]]:
    """Categories as choices, shown as "Parent › Child" and sorted by that path."""
    categories = load_categories()
    by_id = {str(c["id"]): c for c in categories}

    def path(category: Dict[str, Any]) -> str:
        names, seen = [], set()
        while category and str(category["id"]) not in seen:
            seen.add(str(category["id"]))
            names.append(str(category.get("name") or "").replace("&amp;", "&"))
            category = by_id.get(str(category.get("parent") or 0))
        return " › ".join(reversed(names))

    choices = [
        {"value": str(c["id"]), "label": f"{path(c)} ({int(c.get('count') or 0)})"}
        for c in categories
    ]
    return sorted(choices, key=lambda choice: choice["label"].casefold())


def _with_descendants(category_ids: Iterable[str]) -> Set[str]:
    """Selected categories plus all their sub-categories."""
    selected = {str(cid) for cid in category_ids if str(cid)}
    if not selected:
        return set()
    children: Dict[str, List[str]] = {}
    for category in load_categories():
        children.setdefault(str(category.get("parent") or 0), []).append(str(category["id"]))
    result, stack = set(), list(selected)
    while stack:
        cid = stack.pop()
        if cid in result:
            continue
        result.add(cid)
        stack.extend(children.get(cid, []))
    return result


# --------------------------------------------------------------------------- #
# Filters
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class StoryFilters:
    stores: Tuple[str, ...] = ()  # empty = every store
    skip_recent_days: int = 0
    min_price: float = 0.0
    max_price: float = 0.0  # 0 = no limit
    include_categories: Tuple[str, ...] = ()
    exclude_keywords: Tuple[str, ...] = ()
    min_rating: float = 0.0
    min_reviews: int = 0
    on_sale_only: bool = False
    mix_stores: bool = True

    @classmethod
    def from_options(cls, options: Dict[str, Any]) -> "StoryFilters":
        def as_tuple(value: Any) -> Tuple[str, ...]:
            if isinstance(value, str):
                value = value.split(",")
            return tuple(str(v).strip() for v in value or () if str(v).strip())

        keywords = str(options.get("exclude_keywords") or "")
        return cls(
            stores=as_tuple(options.get("stores")),
            skip_recent_days=int(options.get("skip_recent_days") or 0),
            min_price=float(options.get("min_price") or 0),
            max_price=float(options.get("max_price") or 0),
            include_categories=as_tuple(options.get("include_categories")),
            exclude_keywords=tuple(k.strip().casefold() for k in re.split(r"[\n,]+", keywords) if k.strip()),
            min_rating=float(options.get("min_rating") or 0),
            min_reviews=int(options.get("min_reviews") or 0),
            on_sale_only=bool(options.get("on_sale_only")),
            mix_stores=bool(options.get("mix_stores", True)),
        )


def _rejection_reason(
    product: Dict[str, Any],
    filters: StoryFilters,
    *,
    include_ids: Set[str],
    last_posted: Dict[str, dt.datetime],
    now: dt.datetime,
) -> Optional[str]:
    if not product_image(product):
        return "no image"
    if filters.stores and product_store(product) not in filters.stores:
        return "store not selected"
    price = product_price(product)
    if filters.min_price > 0 and (price is None or price < filters.min_price):
        return "price below minimum"
    if filters.max_price > 0 and (price is None or price > filters.max_price):
        return "price above maximum"
    if filters.on_sale_only and not product.get("on_sale"):
        return "not on sale"
    categories = _product_category_ids(product)
    if include_ids and not categories & include_ids:
        return "category not included"
    name = str(product.get("name") or "").casefold()
    if filters.exclude_keywords and any(keyword in name for keyword in filters.exclude_keywords):
        return "title keyword excluded"
    try:
        rating = float(product.get("average_rating") or 0)
    except (TypeError, ValueError):
        rating = 0.0
    if filters.min_rating > 0 and rating < filters.min_rating:
        return "rating too low"
    if filters.min_reviews > 0 and int(product.get("rating_count") or 0) < filters.min_reviews:
        return "too few reviews"
    posted = last_posted.get(product_key(product))
    if filters.skip_recent_days > 0 and posted and now - posted < dt.timedelta(days=filters.skip_recent_days):
        return "posted recently"
    return None


def _rank(products: List[Dict[str, Any]], last_posted: Dict[str, dt.datetime], mix_stores: bool) -> List[Dict[str, Any]]:
    """Never-posted first (random order), then the longest-ago posted; optionally alternate stores."""
    products = list(products)
    random.shuffle(products)
    products.sort(key=lambda p: last_posted.get(product_key(p)) or dt.datetime.min)
    if not mix_stores:
        return products
    queues: Dict[str, List[Dict[str, Any]]] = {}
    for product in products:
        queues.setdefault(product_store(product), []).append(product)
    order = list(queues)
    random.shuffle(order)
    mixed: List[Dict[str, Any]] = []
    while any(queues.values()):
        for store in order:
            if queues[store]:
                mixed.append(queues[store].pop(0))
    return mixed


def select_products(options: Dict[str, Any]) -> Dict[str, Any]:
    """All published products run through the filters: ranked eligible list + stats."""
    filters = StoryFilters.from_options(options)
    result = list_published_products()
    if result.get("error"):
        logger.warning("Story filters: unable to load all WooCommerce products: %s", result["error"])
    products = [p for p in result.get("items") or [] if isinstance(p, dict)]
    last_posted = last_published_at(product_key(p) for p in products)
    include_ids = _with_descendants(filters.include_categories)
    now = dt.datetime.utcnow()

    eligible: List[Dict[str, Any]] = []
    rejected: Counter = Counter()
    for product in products:
        reason = _rejection_reason(
            product, filters,
            include_ids=include_ids,
            last_posted=last_posted, now=now,
        )
        if reason:
            rejected[reason] += 1
        else:
            eligible.append(product)

    return {
        "error": result.get("error"),
        "total": len(products),
        "by_store": dict(Counter(product_store(p) for p in products)),
        "eligible": _rank(eligible, last_posted, filters.mix_stores),
        "eligible_by_store": dict(Counter(product_store(p) for p in eligible)),
        "rejected": dict(rejected.most_common()),
        "last_posted": last_posted,
    }


# --------------------------------------------------------------------------- #
# Story candidates
# --------------------------------------------------------------------------- #
def story_affiliate_link(product: Dict[str, Any]) -> str:
    """The link for the story sticker and BUY reply: current Amazon tag, short AliExpress link."""
    link = str(product.get("external_url") or "").strip()
    store = product_store(product)
    if store == STORE_AMAZON:
        return with_current_store_tag(link)
    if store == STORE_ALIEXPRESS:
        match = ALIEXPRESS_ITEM_ID_RE.search(link)
        return shareable_affiliate_link(link, match.group(1)) if match else link
    return link or str(product.get("permalink") or "")


def to_story_candidate(product: Dict[str, Any]) -> Dict[str, str]:
    image_url = product_image(product)
    price = product_price(product)
    return {
        "product_id": product_key(product),
        "store": product_store(product),
        "price": f"{price:.2f}" if price is not None else "",
        "title": str(product.get("name") or ""),
        "description": str(product.get("short_description") or product.get("description") or ""),
        "caption": "",
        "affiliate_link": story_affiliate_link(product),
        "product_url": str(product.get("permalink") or ""),
        "compose_source": image_url,
        "publish_source": image_url,
    }


def preview_selection(options: Dict[str, Any], sample_size: int = 12) -> Dict[str, Any]:
    """What the next run would choose from, for the Automation page (no links are generated)."""
    selection = select_products(options)
    last_posted = selection["last_posted"]
    sample = []
    for product in selection["eligible"][:sample_size]:
        posted = last_posted.get(product_key(product))
        price = product_price(product)
        sample.append({
            "product_id": product_key(product),
            "title": str(product.get("name") or ""),
            "store": product_store(product),
            "price": f"{price:.2f}" if price is not None else "",
            "image_url": product_image(product),
            "product_url": str(product.get("permalink") or ""),
            "last_posted_at": posted.isoformat() + "Z" if posted else None,
        })
    return {
        "error": selection["error"],
        "total": selection["total"],
        "by_store": selection["by_store"],
        "eligible_count": len(selection["eligible"]),
        "eligible_by_store": selection["eligible_by_store"],
        "rejected": selection["rejected"],
        "next_up": sample,
    }


# --------------------------------------------------------------------------- #
# Automation page fields
# --------------------------------------------------------------------------- #
STORY_FILTER_FIELDS: Tuple[OptionField, ...] = (
    OptionField("stores", "Stores", "multi", (), choices=STORE_CHOICES,
                help="None ticked = every store."),
    OptionField("skip_recent_days", "Skip products posted in the last N days", "int", 14, min=0, max=365,
                help="0 = allow repeats. Never-posted products always go first."),
    OptionField("min_price", "Min price ($)", "float", 0, min=0, help="0 = no minimum."),
    OptionField("max_price", "Max price ($)", "float", 0, min=0, help="0 = no maximum."),
    OptionField("min_rating", "Min website rating (0-5)", "float", 0, min=0, max=5,
                help="From WooCommerce reviews. 0 = off; products with no reviews have rating 0."),
    OptionField("min_reviews", "Min website reviews", "int", 0, min=0, help="0 = off."),
    OptionField("on_sale_only", "Only products on sale", "bool", False),
    OptionField("mix_stores", "Alternate stores in each run", "bool", True,
                help="E.g. Amazon, AliExpress, Amazon, … instead of whatever comes up."),
    OptionField("include_categories", "Categories", "multi", (), choices_provider=category_choices,
                help="Stories use only the ticked categories (and their sub-categories). None ticked = every category."),
    OptionField("exclude_keywords", "Skip titles containing (one per line, e.g. a brand)", "text", ""),
)
