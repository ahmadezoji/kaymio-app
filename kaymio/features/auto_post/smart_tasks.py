"""Smart Discovery scheduled tasks: one per marketplace, independent of the classic tasks.

Each has its own on/off, run time, "every N days", weekdays and filters on the
Automation page, so classic and smart discovery can run alone or side by side.
After discovery they use the same Telegram approval and publishing as the classic tasks.
"""
from __future__ import annotations

import logging
import os
from typing import List

from kaymio.config import TRUTHY_VALUES
from kaymio.database.auto_post import known_candidate_asins
from kaymio.features.auto_post import config
from kaymio.features.auto_post.aliexpress import (
    MAX_PRICE,
    MIN_ORDERS,
    MIN_POSITIVE_RATE,
    MIN_PRICE,
    WEBSITE_BOOST_PROMPT as ALIEXPRESS_BOOST_PROMPT,
    AliExpressCriteria,
    collect_aliexpress_candidates,
    configured_aliexpress_client,
)
from kaymio.features.auto_post.approval import notify
from kaymio.features.auto_post.discovery import collect_amazon_candidates, hydrate_amazon_candidate
from kaymio.features.auto_post.task import propose_products
from kaymio.features.catalog import load_website_catalog, rotate
from kaymio.features.events import get_active_event
from kaymio.features.smart_discovery import Selection, load_settings, run_smart_discovery
from kaymio.integrations.telegram import get_telegram_settings
from kaymio.tasks import OptionField, ScheduledTask, TaskSettings, register_task
from kaymio.tasks.scheduler import parse_weekdays

logger = logging.getLogger(__name__)


def _env(name: str, default: str) -> str:
    return os.getenv(f"SMART_DISCOVERY_{name}", default)


SUGGESTIONS_PER_RUN = int(_env("SUGGESTIONS_PER_RUN", "3"))


def _require_telegram() -> None:
    if not get_telegram_settings().is_configured:
        # Approval is mandatory; never publish without a way to ask for it.
        raise RuntimeError("Telegram is not configured (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID).")


def _propose(selections: List[Selection], *, source_label: str, image_count: int, boost_prompt: str, event) -> None:
    if not selections:
        min_score = load_settings().min_score
        notify(f"🧠 Smart discovery ({source_label}): no new product scored ≥ {min_score} this run.")
        return
    propose_products(
        [selection.product for selection in selections],
        image_count=image_count,
        website_boost_prompt=boost_prompt,
        event=event,
        insights={selection.product.asin: selection.insight for selection in selections},
    )


# --------------------------------------------------------------------------- #
# Amazon
# --------------------------------------------------------------------------- #
def run_smart_amazon(settings: TaskSettings) -> None:
    _require_telegram()
    options = settings.options
    event = get_active_event()
    lists = list(event.amazon_lists if event else []) + rotate(config.split_source_urls(options["extra_lists"]))
    selections = run_smart_discovery(
        "amazon",
        settings=load_settings(),
        collect=lambda queries, max_items: collect_amazon_candidates(queries, lists, limit=max_items),
        hydrate=lambda candidate: hydrate_amazon_candidate(candidate, canopy_fallback=config.CANOPY_FALLBACK),
        catalog=load_website_catalog(),
        exclude_ids=known_candidate_asins(),
        limit=int(options["suggestions_per_run"]),
        event=event,
        min_rating=float(options["min_rating"]),
    )
    _propose(selections, source_label="Amazon", image_count=int(options["image_count"]),
             boost_prompt=config.WEBSITE_BOOST_PROMPT, event=event)


SMART_AMAZON_TASK = ScheduledTask(
    key="smart_discovery_amazon",
    label="Smart discovery (Amazon)",
    description=(
        "Finds surprising, useful, shareable Amazon products: rotates discovery modes, searches with "
        "AI keywords (cached daily), filters ~120 candidates without AI and scores the best few in one "
        "cheap AI request. Products scoring above the minimum go to Telegram for approval."
    ),
    run=run_smart_amazon,
    default_enabled=_env("AMAZON_ENABLED", "1").lower() in TRUTHY_VALUES,
    default_run_time=_env("AMAZON_TIME", "11:00"),
    default_every_days=int(_env("AMAZON_EVERY_DAYS", "2")),
    default_weekdays=parse_weekdays(_env("AMAZON_WEEKDAYS", "")),
    option_fields=(
        OptionField("suggestions_per_run", "Suggestions per run", "int", SUGGESTIONS_PER_RUN, min=1, max=10,
                    help="Top-scoring products sent to Telegram (each approved separately)."),
        OptionField("image_count", "Images per post", "int", config.IMAGE_COUNT, min=1, max=10),
        OptionField("min_rating", "Minimum rating", "float", config.MIN_RATING, min=0, max=5),
        OptionField("extra_lists", "Extra Amazon lists (one per line)", "text", config.SOURCE_URLS,
                    help="Added to the AI keyword searches as more candidates."),
    ),
)


# --------------------------------------------------------------------------- #
# AliExpress
# --------------------------------------------------------------------------- #
def run_smart_aliexpress(settings: TaskSettings) -> None:
    _require_telegram()
    client = configured_aliexpress_client()
    options = settings.options
    event = get_active_event()
    criteria = AliExpressCriteria(
        queries=[],
        min_orders=int(options["min_orders"]),
        min_positive_rate=float(options["min_positive_rate"]),
        min_price=float(options["min_price"]),
        max_price=float(options["max_price"]),
    )
    selections = run_smart_discovery(
        "aliexpress",
        settings=load_settings(),
        collect=lambda queries, max_items: collect_aliexpress_candidates(queries, criteria, client, limit=max_items),
        hydrate=lambda candidate: candidate.product,
        catalog=load_website_catalog(),
        exclude_ids=known_candidate_asins(),
        limit=int(options["suggestions_per_run"]),
        event=event,
        extra_queries=event.aliexpress_queries if event else (),
    )
    _propose(selections, source_label="AliExpress", image_count=int(options["image_count"]),
             boost_prompt=ALIEXPRESS_BOOST_PROMPT, event=event)


SMART_ALIEXPRESS_TASK = ScheduledTask(
    key="smart_discovery_aliexpress",
    label="Smart discovery (AliExpress)",
    description=(
        "Same Smart Discovery engine for AliExpress (Affiliate API search with AI keywords). "
        "Products scoring above the minimum go to Telegram for approval."
    ),
    run=run_smart_aliexpress,
    default_enabled=_env("ALIEXPRESS_ENABLED", "1").lower() in TRUTHY_VALUES,
    default_run_time=_env("ALIEXPRESS_TIME", "18:00"),
    default_every_days=int(_env("ALIEXPRESS_EVERY_DAYS", "2")),
    default_weekdays=parse_weekdays(_env("ALIEXPRESS_WEEKDAYS", "")),
    option_fields=(
        OptionField("suggestions_per_run", "Suggestions per run", "int", SUGGESTIONS_PER_RUN, min=1, max=10,
                    help="Top-scoring products sent to Telegram (each approved separately)."),
        OptionField("image_count", "Images per post", "int", config.IMAGE_COUNT, min=1, max=10),
        OptionField("min_orders", "Minimum recent orders", "int", MIN_ORDERS, min=0),
        OptionField("min_positive_rate", "Minimum positive feedback (%)", "float", MIN_POSITIVE_RATE, min=0, max=100),
        OptionField("min_price", "Minimum price (USD)", "float", MIN_PRICE, min=0),
        OptionField("max_price", "Maximum price (USD)", "float", MAX_PRICE, min=0),
    ),
)


def register_smart_discovery_tasks() -> None:
    register_task(SMART_AMAZON_TASK)
    register_task(SMART_ALIEXPRESS_TASK)
