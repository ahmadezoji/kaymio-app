"""Fully-normalized ORM models mirroring the legacy app_state.json shape.

Source of truth per product is ``platforms`` + ``assets`` + the global
``last_product_id``. The legacy ``preview`` / ``form_values`` / ``results``
blobs are derived and intentionally not persisted.
"""
from __future__ import annotations

import datetime as dt
from typing import List

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def _utcnow() -> dt.datetime:
    return dt.datetime.utcnow()


class Product(Base):
    __tablename__ = "products"

    id: Mapped[str] = mapped_column(String(512), primary_key=True)
    market: Mapped[str | None] = mapped_column(String(64))
    sku_or_url: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime, default=_utcnow, onupdate=_utcnow
    )

    platforms: Mapped[List["ProductPlatform"]] = relationship(
        back_populates="product",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    assets: Mapped[List["ProductAsset"]] = relationship(
        back_populates="product",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class ProductPlatform(Base):
    __tablename__ = "product_platforms"
    __table_args__ = (UniqueConstraint("product_id", "platform", name="uq_product_platform"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[str] = mapped_column(
        String(512), ForeignKey("products.id", ondelete="CASCADE"), index=True
    )
    # pinterest | instagram_feed | instagram_story | instagram_reel | youtube | tiktok | website
    platform: Mapped[str] = mapped_column(String(32))

    # Promoted, commonly-queried scalar columns (nullable; not every platform sets them).
    status: Mapped[str | None] = mapped_column(String(64))
    title: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    caption: Mapped[str | None] = mapped_column(Text)
    affiliate_link: Mapped[str | None] = mapped_column(Text)
    product_url: Mapped[str | None] = mapped_column(Text)
    pin_id: Mapped[str | None] = mapped_column(String(191))
    pin_url: Mapped[str | None] = mapped_column(Text)
    instagram_media_id: Mapped[str | None] = mapped_column(String(191))
    generated_image_path: Mapped[str | None] = mapped_column(Text)
    generated_video_path: Mapped[str | None] = mapped_column(Text)
    video_url: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime, default=_utcnow, onupdate=_utcnow
    )

    product: Mapped["Product"] = relationship(back_populates="platforms")
    attributes: Mapped[List["PlatformAttribute"]] = relationship(
        back_populates="platform_row",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    tags: Mapped[List["PlatformTag"]] = relationship(
        back_populates="platform_row",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class PlatformAttribute(Base):
    """Long-tail scalar key/values for a platform that aren't promoted to columns."""

    __tablename__ = "platform_attributes"
    __table_args__ = (
        UniqueConstraint("platform_id", "attr_key", name="uq_platform_attr"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    platform_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("product_platforms.id", ondelete="CASCADE"), index=True
    )
    attr_key: Mapped[str] = mapped_column(String(191))
    attr_value: Mapped[str | None] = mapped_column(Text)

    platform_row: Mapped["ProductPlatform"] = relationship(back_populates="attributes")


class PlatformTag(Base):
    """List-valued platform fields (tags / hashtags / keywords)."""

    __tablename__ = "platform_tags"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    platform_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("product_platforms.id", ondelete="CASCADE"), index=True
    )
    # tags | instagram_hashtags | tiktok_hashtags | youtube_keywords
    tag_type: Mapped[str] = mapped_column(String(48))
    value: Mapped[str] = mapped_column(String(255))
    position: Mapped[int] = mapped_column(Integer, default=0)

    platform_row: Mapped["ProductPlatform"] = relationship(back_populates="tags")


class ProductAsset(Base):
    """Per-product media references. Scalars use position 0; lists use 0..n."""

    __tablename__ = "product_assets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[str] = mapped_column(
        String(512), ForeignKey("products.id", ondelete="CASCADE"), index=True
    )
    asset_key: Mapped[str] = mapped_column(String(64))
    value: Mapped[str] = mapped_column(Text)
    position: Mapped[int] = mapped_column(Integer, default=0)

    product: Mapped["Product"] = relationship(back_populates="assets")


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(191), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    email: Mapped[str | None] = mapped_column(String(191))
    role: Mapped[str] = mapped_column(String(32), default="admin")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow)


class AppMeta(Base):
    """Global key/value config (e.g. last_product_id)."""

    __tablename__ = "app_meta"

    key: Mapped[str] = mapped_column(String(191), primary_key=True)
    value: Mapped[str | None] = mapped_column(Text)


class InstagramSchedulerState(Base):
    """Instagram story scheduler state (last_run_date, etc.)."""

    __tablename__ = "instagram_scheduler_state"

    key: Mapped[str] = mapped_column(String(191), primary_key=True)
    value: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class InstagramMediaReplyRoute(Base):
    """Maps Instagram media IDs to product/affiliate info for story/reel replies."""

    __tablename__ = "instagram_media_reply_routes"

    media_id: Mapped[str] = mapped_column(String(191), primary_key=True)
    product_id: Mapped[str | None] = mapped_column(String(191))
    affiliate_link: Mapped[str | None] = mapped_column(Text)
    product_url: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    reply_surface: Mapped[str | None] = mapped_column(String(64))
    published_at: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class InstagramCommentReplyState(Base):
    """Tracks Instagram comment reply status and metadata."""

    __tablename__ = "instagram_comment_reply_states"

    comment_id: Mapped[str] = mapped_column(String(191), primary_key=True)
    reply_data: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class Collection(Base):
    """An Instagram FEED collection (e.g. "Summer Seaside") with a WordPress landing page."""

    __tablename__ = "collections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(191))
    slug: Mapped[str] = mapped_column(String(191), unique=True, index=True)
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), default="draft")  # draft | published
    product_source: Mapped[str] = mapped_column(String(16), default="woocommerce")  # woocommerce | amazon

    # AI-generated content
    caption: Mapped[str | None] = mapped_column(Text)
    hashtags: Mapped[str | None] = mapped_column(Text)  # JSON-encoded list
    landing_page_html: Mapped[str | None] = mapped_column(Text)

    # Publish results
    wordpress_page_id: Mapped[str | None] = mapped_column(String(191))
    wordpress_page_url: Mapped[str | None] = mapped_column(Text)
    instagram_media_id: Mapped[str | None] = mapped_column(String(191))
    published_at: Mapped[dt.datetime | None] = mapped_column(DateTime)

    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)

    products: Mapped[List["CollectionProduct"]] = relationship(
        back_populates="collection",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="CollectionProduct.position",
    )


class CollectionProduct(Base):
    """A product selected for a collection, sourced from WooCommerce or Amazon."""

    __tablename__ = "collection_products"
    __table_args__ = (
        UniqueConstraint("collection_id", "source", "external_id", name="uq_collection_product_source"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    collection_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("collections.id", ondelete="CASCADE"), index=True
    )
    source: Mapped[str] = mapped_column(String(16), default="woocommerce")  # woocommerce | amazon
    external_id: Mapped[str] = mapped_column(String(64), default="")  # wc product id or ASIN
    wc_product_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # legacy column, kept for old rows
    title: Mapped[str | None] = mapped_column(Text)
    product_url: Mapped[str | None] = mapped_column(Text)
    image_url: Mapped[str | None] = mapped_column(Text)
    price: Mapped[str | None] = mapped_column(String(64))
    affiliate_link: Mapped[str | None] = mapped_column(Text)
    position: Mapped[int] = mapped_column(Integer, default=0)

    collection: Mapped["Collection"] = relationship(back_populates="products")


class OAuthCredential(Base):
    """OAuth tokens for external platforms (Instagram, YouTube, TikTok, Pinterest, etc.)."""

    __tablename__ = "oauth_credentials"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    platform: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    client_id: Mapped[str | None] = mapped_column(Text)
    client_secret: Mapped[str | None] = mapped_column(Text)
    access_token: Mapped[str | None] = mapped_column(Text)
    refresh_token: Mapped[str | None] = mapped_column(Text)
    token_type: Mapped[str] = mapped_column(String(32), default="bearer")
    user_id: Mapped[str | None] = mapped_column(String(191))
    expires_at: Mapped[dt.datetime | None] = mapped_column(DateTime)
    scope: Mapped[str | None] = mapped_column(Text)
    raw_data: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class ScheduledTaskSetting(Base):
    """UI overrides for a background scheduled task; .env values are the defaults."""

    __tablename__ = "scheduled_task_settings"

    task_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    run_time: Mapped[str] = mapped_column(String(5))  # HH:MM, server local time
    every_days: Mapped[int | None] = mapped_column(Integer)  # run every N days (1 = daily)
    weekdays: Mapped[str | None] = mapped_column(String(32))  # "0,3" = Mon+Thu; empty = any day
    options: Mapped[str | None] = mapped_column(Text)  # JSON-encoded dict
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class AutoPostCandidate(Base):
    """An Amazon/AliExpress product proposed by an auto-post task and its approval/publish lifecycle."""

    __tablename__ = "auto_post_candidates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    asin: Mapped[str] = mapped_column(String(16), unique=True, index=True)
    # pending_approval | rejected | expired | publishing | published | failed
    status: Mapped[str] = mapped_column(String(32), index=True, default="pending_approval")
    title: Mapped[str | None] = mapped_column(Text)
    product_url: Mapped[str | None] = mapped_column(Text)
    image_url: Mapped[str | None] = mapped_column(Text)
    product_data: Mapped[str | None] = mapped_column(Text)  # JSON: AmazonProduct
    content: Mapped[str | None] = mapped_column(Text)  # JSON: generated captions/descriptions

    telegram_chat_id: Mapped[str | None] = mapped_column(String(64))
    telegram_message_id: Mapped[int | None] = mapped_column(Integer)

    website_product_url: Mapped[str | None] = mapped_column(Text)
    instagram_media_id: Mapped[str | None] = mapped_column(String(191))
    ai_image_path: Mapped[str | None] = mapped_column(Text)  # generated hero image (storage-relative)
    pinterest_pin_url: Mapped[str | None] = mapped_column(Text)
    ai_video_path: Mapped[str | None] = mapped_column(Text)  # generated Reel video (storage-relative)
    instagram_reel_id: Mapped[str | None] = mapped_column(String(191))
    pinterest_video_pin_url: Mapped[str | None] = mapped_column(Text)
    youtube_video_url: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)
    decided_at: Mapped[dt.datetime | None] = mapped_column(DateTime)
    published_at: Mapped[dt.datetime | None] = mapped_column(DateTime)


class PromoEvent(Base):
    """A shopping event (Black Friday, Christmas, ...) that steers discovery and copy while active."""

    __tablename__ = "promo_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120))
    start_date: Mapped[dt.date] = mapped_column(Date)
    end_date: Mapped[dt.date] = mapped_column(Date)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # One per line; tried before the task's own lists/keywords while the event is active.
    amazon_lists: Mapped[str | None] = mapped_column(Text)
    aliexpress_queries: Mapped[str | None] = mapped_column(Text)
    hashtags: Mapped[str | None] = mapped_column(Text)  # comma/space separated, without '#'
    # Caption line; {event} and {discount} are filled in (discount line is dropped when unknown).
    caption_line: Mapped[str | None] = mapped_column(Text)
    website_category: Mapped[str | None] = mapped_column(String(191))
    min_discount_percent: Mapped[int] = mapped_column(Integer, default=0)
    source: Mapped[str] = mapped_column(String(32), default="manual")  # manual | preset | ai
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class ProductEvaluation(Base):
    """AI + formula score of a discovered product, kept so a product is never analysed twice."""

    __tablename__ = "product_evaluations"
    __table_args__ = (UniqueConstraint("source", "product_id", name="uq_product_evaluation"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(16))  # amazon | aliexpress
    product_id: Mapped[str] = mapped_column(String(32))  # ASIN or AliExpress id
    title: Mapped[str | None] = mapped_column(Text)
    mode: Mapped[str] = mapped_column(String(32))
    total_score: Mapped[int] = mapped_column(Integer, default=0)
    scores: Mapped[str | None] = mapped_column(Text)  # JSON: per-criterion points
    insight: Mapped[str | None] = mapped_column(Text)  # JSON: why / problem / hook
    rejected: Mapped[bool] = mapped_column(Boolean, default=False)
    reject_reason: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow, index=True)


class AiUsageLog(Base):
    """One row per AI request made by background features, for cost tracking and budgets."""

    __tablename__ = "ai_usage_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    feature: Mapped[str] = mapped_column(String(64))  # e.g. smart_discovery.keywords
    model: Mapped[str] = mapped_column(String(64))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    estimated_cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow, index=True)


class StoryPublishLog(Base):
    """One row per product published as a scheduled Instagram story, to avoid repeats."""

    __tablename__ = "story_publish_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[str] = mapped_column(String(64), index=True)  # e.g. wc:123
    store: Mapped[str | None] = mapped_column(String(16))  # amazon | aliexpress | other
    title: Mapped[str | None] = mapped_column(Text)
    image_url: Mapped[str | None] = mapped_column(Text)
    product_url: Mapped[str | None] = mapped_column(Text)
    price: Mapped[str | None] = mapped_column(String(32))
    media_id: Mapped[str | None] = mapped_column(String(191))
    trigger: Mapped[str | None] = mapped_column(String(16))  # schedule | manual
    published_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_utcnow, index=True)
