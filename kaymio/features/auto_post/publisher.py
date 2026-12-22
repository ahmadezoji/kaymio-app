"""Publish an approved candidate: kaymio.com, AI hero image, Instagram, Pinterest, AI video.

Order: website (original product images) -> AI hero image generated from the
primary photo (only when "Use AI image" was ticked on Telegram) -> Instagram
carousel (AI image first when used, then the originals) -> Pinterest pin (the AI
image, or the original main image, linking to the affiliate URL) -> when
"Generate AI video" was ticked: AI video from the primary photo -> Instagram
Reel -> Pinterest video pin -> YouTube Short (its description links to the
kaymio.com product page created in the first step).

Each step stores its result as soon as it succeeds, so a retry after a
partial failure (e.g. website done, Instagram failed) only redoes what's left.
"""
from __future__ import annotations

import datetime as dt
import logging
from typing import Any, Dict, List, Optional

from kaymio.database.auto_post import (
    STATUS_FAILED,
    STATUS_PUBLISHED,
    get_candidate,
    update_candidate,
)
from kaymio.database.instagram_state import register_media_reply_route
from kaymio.features.auto_post import config
from kaymio.features.auto_post.content import AutoPostContent
from kaymio.features.auto_post.video_concept import (
    PLATFORM_INSTAGRAM,
    PLATFORM_PINTEREST,
    PLATFORM_YOUTUBE,
    build_video_concept,
    build_video_prompt,
    cta_text,
)
from kaymio.integrations.amazon.amazon_crawler import AmazonProduct
from kaymio.integrations.instagram.instagram_api_helper import (
    get_latest_instagram_media_id,
    publish_instagram_carousel,
    publish_instagram_post,
    publish_instagram_reel,
)
from kaymio.integrations.pintrest.pinterest_helper import create_pinterest_pin, create_pinterest_video_pin
from kaymio.integrations.youtube.youtube_api_helper import publish_short_video
from kaymio.utils.image_utils import cover_to_size, pad_to_canvas
from kaymio.utils.media_storage import (
    build_public_media_url,
    delete_media,
    download_image_bytes,
    load_media,
    save_generated_image,
    save_generated_video,
)
from kaymio.utils import gemini_omni_video
from kaymio.utils.video_text_overlay import add_text_overlays
from kaymio.utils.openai_helper import edit_image, generate_product_scene_concept, generate_youtube_metadata
from kaymio.wordpress.wordpress_api_helper import (
    create_woocommerce_product,
    ensure_woocommerce_category,
    find_wordpress_nearest_category,
)

logger = logging.getLogger(__name__)

PINTEREST_COVER_FRAME_SECONDS = 2  # whole seconds (Pinterest rule); the hook text is on screen then


def publish_candidate(candidate_id: int) -> Dict[str, Any]:
    """Run every publish step for a candidate already marked ``publishing``.

    Returns the updated candidate; on failure the candidate is marked ``failed``
    with the error and the exception is re-raised.
    """
    candidate = get_candidate(candidate_id)
    if candidate is None:
        raise LookupError(f"Auto-post candidate {candidate_id} not found.")
    product = AmazonProduct.from_dict(candidate["product_data"])
    content = AutoPostContent.from_dict(candidate["content"])

    try:
        website_url = candidate.get("website_product_url") or ""
        if not website_url:
            website_url = publish_to_website(product, content)
            update_candidate(candidate_id, website_product_url=website_url)

        ai_image: Optional[bytes] = None
        if config.AI_IMAGE_ENABLED and content.use_ai_image:
            ai_image = _ensure_ai_image(candidate_id, candidate.get("ai_image_path") or "", product, content)

        media_id = candidate.get("instagram_media_id") or ""
        if not media_id:
            media_id = publish_to_instagram(product, content, website_url=website_url, lead_image=ai_image)
            update_candidate(candidate_id, instagram_media_id=media_id)

        if config.PINTEREST_ENABLED and not candidate.get("pinterest_pin_url"):
            pin_url = publish_to_pinterest(product, content, ai_image)
            update_candidate(candidate_id, pinterest_pin_url=pin_url)

        if config.AI_VIDEO_ENABLED and content.use_ai_video:
            _publish_video_steps(candidate_id, candidate, product, content, website_url=website_url)
    except Exception as exc:
        logger.exception("Auto-post publish failed for candidate %s", candidate_id)
        update_candidate(candidate_id, status=STATUS_FAILED, error=f"{type(exc).__name__}: {exc}")
        raise

    return update_candidate(
        candidate_id,
        status=STATUS_PUBLISHED,
        error=None,
        published_at=dt.datetime.utcnow(),
    )


def publish_to_website(product: AmazonProduct, content: AutoPostContent) -> str:
    """Create the WooCommerce external product and return its permalink."""
    price_value = product.price_value
    if not price_value:
        raise ValueError(f"Product {product.asin} has no usable price ({product.price!r}).")

    category_id = None
    if product.category:
        try:
            category_id = find_wordpress_nearest_category(product.category)
        except Exception as exc:
            logger.warning("Category lookup failed for %r: %s", product.category, exc)
    extra_category_ids = []
    if content.event_category:
        try:
            event_category_id = ensure_woocommerce_category(content.event_category)
        except Exception as exc:
            event_category_id = None
            logger.warning("Event category %r failed: %s", content.event_category, exc)
        if event_category_id:
            extra_category_ids.append(event_category_id)

    # A real discount shows as a sale on the store: regular = original price, sale = current price.
    original_price = product.list_price_value

    # WooCommerce sideloads remote image URLs itself, so no local download is needed.
    product_url = create_woocommerce_product(
        name=content.title,
        description=content.website_description,
        price=f"{(original_price or price_value):.2f}",
        sale_price=f"{price_value:.2f}" if original_price else None,
        extra_category_ids=extra_category_ids,
        tags=content.website_tags,
        images=list(content.image_urls),
        affiliate_link=product.affiliate_link,
        category_id=category_id,
        # AliExpress affiliate links are opaque short links; the SKU keeps the id for de-duplication.
        sku=f"AE-{product.asin}" if product.source == "aliexpress" else None,
    )
    if not product_url:
        raise RuntimeError("WooCommerce did not create the product (check WC credentials and logs).")
    logger.info("Auto-post: created WooCommerce product %s for %s", product_url, product.asin)
    return product_url


def build_ai_image_prompt(product: AmazonProduct, content: AutoPostContent) -> str:
    """Strict keep-the-product-identical prompt plus the product-specific scene concept."""
    concept = content.ai_image_concept or generate_product_scene_concept(content.title, _summary(product))
    if not concept:
        return config.AI_IMAGE_PROMPT
    return f"{config.AI_IMAGE_PROMPT}\nScene concept (environment only, product unchanged): {concept}"


def generate_ai_image(product: AmazonProduct, content: AutoPostContent) -> bytes:
    """Place the product's primary (hero) photo into a new scene with the configured OpenAI model.

    Only the hero image is sent, so the model has a single, unambiguous product reference.
    """
    if not content.image_urls:
        raise RuntimeError("Product has no image to generate the AI hero image from.")
    hero = download_image_bytes(content.image_urls[0])
    return edit_image(
        hero,
        prompt=build_ai_image_prompt(product, content),
        context=f"{content.title}. {_summary(product)}",
        aspect_ratio=config.AI_IMAGE_ASPECT_RATIO,
        model=config.AI_IMAGE_MODEL,
        quality=config.AI_IMAGE_QUALITY,
        input_fidelity=config.AI_IMAGE_INPUT_FIDELITY,
    )


def _summary(product: AmazonProduct) -> str:
    return " ".join(product.bullets[:3]) or product.description or product.title


def _ensure_ai_image(
    candidate_id: int,
    stored_path: str,
    product: AmazonProduct,
    content: AutoPostContent,
) -> bytes:
    """Reuse the stored AI image on retries; generate and store it otherwise."""
    existing = load_media(stored_path)
    if existing:
        return existing
    image = generate_ai_image(product, content)
    update_candidate(candidate_id, ai_image_path=save_generated_image(image))
    logger.info("Auto-post: generated AI hero image for %s with %s", product.asin, config.AI_IMAGE_MODEL)
    return image


def publish_to_pinterest(product: AmazonProduct, content: AutoPostContent, ai_image: Optional[bytes]) -> str:
    """Pin the AI hero image, or the original main photo when no AI image is used.

    Links to the affiliate URL. Returns the pin URL.
    """
    if ai_image:
        pin_image = cover_to_size(ai_image, config.PINTEREST_IMAGE_SIZE)
    else:
        if not content.image_urls:
            raise RuntimeError("Product has no image to pin on Pinterest.")
        # Pad (never crop) the original so the whole product stays visible.
        pin_image = pad_to_canvas(download_image_bytes(content.image_urls[0]), config.PINTEREST_IMAGE_SIZE)
    response = create_pinterest_pin(
        pin_image,
        content.pinterest_title or content.title,
        content.pinterest_description or (product.bullets[0] if product.bullets else content.title),
        product.affiliate_link,
        content.website_tags,
    )
    if not response or response.get("status") == "skipped":
        raise RuntimeError("Pinterest is not configured (access token or board missing).")
    pin_url = str(response.get("url") or "")
    if not pin_url:
        raise RuntimeError("Pinterest did not return a pin URL.")
    logger.info("Auto-post: published Pinterest pin %s for %s", pin_url, product.asin)
    return pin_url


def publish_to_instagram(
    product: AmazonProduct,
    content: AutoPostContent,
    *,
    website_url: str,
    lead_image: Optional[bytes] = None,
) -> str:
    """Publish a feed carousel: ``lead_image`` (if any) first, then the original product photos."""
    relative_paths: List[str] = []
    try:
        if lead_image:
            relative_paths.append(
                save_generated_image(cover_to_size(lead_image, config.FEED_IMAGE_SIZE), suffix=".jpg")
            )
        max_originals = config.INSTAGRAM_CAROUSEL_MAX_ITEMS - len(relative_paths)
        for image_url in content.image_urls[:max_originals]:
            try:
                framed = pad_to_canvas(download_image_bytes(image_url), config.FEED_IMAGE_SIZE)
            except Exception as exc:
                logger.warning("Skipping image %s: %s", image_url, exc)
                continue
            relative_paths.append(save_generated_image(framed, suffix=".jpg"))
        if not relative_paths:
            raise RuntimeError("None of the product images could be prepared for Instagram.")

        public_urls = [build_public_media_url(path) for path in relative_paths]
        if len(public_urls) >= 2:
            response = publish_instagram_carousel(image_urls=public_urls, caption=content.instagram_caption)
        else:
            response = publish_instagram_post(image_url=public_urls[0], caption=content.instagram_caption)
    finally:
        # Instagram has fetched the images once the container is published.
        for path in relative_paths:
            delete_media(path)

    media_id = str(response.get("id") or get_latest_instagram_media_id() or "")
    if not media_id:
        raise RuntimeError("Instagram did not return a media id.")

    # Lets "comment BUY" auto-replies DM the affiliate link for this post.
    register_media_reply_route(
        media_id,
        {
            "product_id": f"{product.source}:{product.asin}",
            "affiliate_link": product.affiliate_link,
            "product_url": website_url,
            "title": content.title,
            "description": product.bullets[0] if product.bullets else product.description,
        },
        reply_surface="feed",
    )
    logger.info("Auto-post: published Instagram media %s for %s", media_id, product.asin)
    return media_id


# --------------------------------------------------------------------------- #
# AI video -> Instagram Reel + Pinterest video pin
# --------------------------------------------------------------------------- #
def _publish_video_steps(
    candidate_id: int,
    candidate: Dict[str, Any],
    product: AmazonProduct,
    content: AutoPostContent,
    *,
    website_url: str,
) -> None:
    """Each step is skipped on retry once it has succeeded (the video is generated only once)."""
    needs_pin = config.PINTEREST_ENABLED and not candidate.get("pinterest_video_pin_url")
    needs_short = config.YOUTUBE_SHORTS_ENABLED and not candidate.get("youtube_video_url")
    if candidate.get("instagram_reel_id") and not needs_pin and not needs_short:
        return
    video_path = _ensure_ai_video(candidate_id, candidate.get("ai_video_path") or "", product, content)
    latest = get_candidate(candidate_id) or candidate
    stored_content = latest.get("content") or {}
    concept = stored_content.get("video_concept") or {}
    has_text = not stored_content.get("ai_video_without_text")
    raw = load_media(video_path) or b""

    if not candidate.get("instagram_reel_id"):
        reel_path = video_path
        reel_video = _platform_video(raw, concept, PLATFORM_INSTAGRAM, has_text=has_text)
        if reel_video is not raw:
            reel_path = save_generated_video(reel_video)
        try:
            reel_id = publish_reel_to_instagram(product, content, video_path=reel_path, website_url=website_url)
        finally:
            if reel_path != video_path:
                delete_media(reel_path)
        update_candidate(candidate_id, instagram_reel_id=reel_id)

    if needs_pin:
        pin_video = _platform_video(raw, concept, PLATFORM_PINTEREST, has_text=has_text)
        pin_url = publish_video_to_pinterest(product, content, pin_video)
        update_candidate(candidate_id, pinterest_video_pin_url=pin_url)

    if needs_short:
        short_video = _platform_video(raw, concept, PLATFORM_YOUTUBE, has_text=has_text)
        short_url = publish_video_to_youtube(product, content, short_video, website_url=website_url)
        update_candidate(candidate_id, youtube_video_url=short_url)

    # Every platform have their own copy now; keep the disk free.
    delete_media(video_path)
    update_candidate(candidate_id, ai_video_path=None)


def ensure_video_concept(candidate_id: int) -> Dict[str, Any]:
    """The stored creative brief, or a new one (saved on the candidate so retries reuse it)."""
    candidate = get_candidate(candidate_id) or {}
    content = dict(candidate.get("content") or {})
    if content.get("video_concept"):
        return content["video_concept"]
    concept = build_video_concept(
        AmazonProduct.from_dict(candidate["product_data"]),
        AutoPostContent.from_dict(content),
        config.AI_VIDEO_SECONDS,
    )
    content["video_concept"] = concept
    update_candidate(candidate_id, content=content)
    return concept


def generate_ai_video(product: AmazonProduct, content: AutoPostContent, concept: Dict[str, Any]) -> bytes:
    """Vertical product ad from the primary (original) photo, driven by the creative brief.

    The original photo is used rather than the AI image: it shows the real product,
    and video models refuse reference images that contain people. It is stored without
    text; each platform gets its own copy with texts drawn by the app (exact spelling).
    """
    if not content.image_urls:
        raise RuntimeError("Product has no image to generate the AI video from.")
    hero = download_image_bytes(content.image_urls[0])
    logger.info("Auto-post: generating a %ss %s video with %s for %s",
                config.AI_VIDEO_SECONDS, config.AI_VIDEO_RESOLUTION, config.AI_VIDEO_MODEL, product.asin)
    video = gemini_omni_video.generate_video(
        prompt=build_video_prompt(
            concept, title=content.title, seconds=config.AI_VIDEO_SECONDS, creative_direction=config.AI_VIDEO_PROMPT
        ),
        image=hero,
        duration_seconds=config.AI_VIDEO_SECONDS,
        aspect_ratio="9:16",
        resolution=config.AI_VIDEO_RESOLUTION,
        model=config.AI_VIDEO_MODEL,
    )
    return video


def _platform_video(raw: bytes, concept: Dict[str, Any], platform: str, *, has_text: bool) -> bytes:
    """The stored video with the hook, closing benefit and this platform's call to action drawn on.

    ``has_text`` marks a video stored before texts were added per platform: used as is.
    """
    if has_text or not config.AI_VIDEO_TEXT_OVERLAY:
        return raw
    return add_text_overlays(
        raw,
        hook_text=concept.get("hook_text", ""),
        end_text=concept.get("end_text", ""),
        cta_text=cta_text(platform),
    )


def _ensure_ai_video(
    candidate_id: int,
    stored_path: str,
    product: AmazonProduct,
    content: AutoPostContent,
) -> str:
    """Storage path of the video: the stored one on retries, otherwise a freshly generated one."""
    if stored_path and load_media(stored_path) is not None:
        return stored_path
    video = generate_ai_video(product, content, ensure_video_concept(candidate_id))
    path = save_generated_video(video)
    stored = dict((get_candidate(candidate_id) or {}).get("content") or {})
    stored["ai_video_without_text"] = True
    update_candidate(candidate_id, ai_video_path=path, content=stored)
    logger.info("Auto-post: generated AI video for %s with %s", product.asin, config.AI_VIDEO_MODEL)
    return path


def publish_reel_to_instagram(
    product: AmazonProduct,
    content: AutoPostContent,
    *,
    video_path: str,
    website_url: str,
) -> str:
    """Publish the video as a Reel with the approved caption (CTA + hashtags)."""
    response = publish_instagram_reel(
        video_url=build_public_media_url(video_path),
        caption=content.instagram_caption,
        share_to_feed=True,
    )
    reel_id = str(response.get("id") or get_latest_instagram_media_id() or "")
    if not reel_id:
        raise RuntimeError("Instagram did not return a Reel media id.")
    register_media_reply_route(
        reel_id,
        {
            "product_id": f"{product.source}:{product.asin}",
            "affiliate_link": product.affiliate_link,
            "product_url": website_url,
            "title": content.title,
            "description": product.bullets[0] if product.bullets else product.description,
        },
        reply_surface="reel",
    )
    logger.info("Auto-post: published Instagram Reel %s for %s", reel_id, product.asin)
    return reel_id


def publish_video_to_pinterest(product: AmazonProduct, content: AutoPostContent, video: bytes) -> str:
    """Video pin linking to the affiliate URL; a frame of the video is the cover.

    (Marketplace photo URLs are often WebP/AVIF, which Pinterest rejects as a cover.)
    """
    if not video:
        raise RuntimeError("The generated video file is missing; it will be generated again on retry.")
    response = create_pinterest_video_pin(
        video,
        content.pinterest_title or content.title,
        content.pinterest_description or (product.bullets[0] if product.bullets else content.title),
        product.affiliate_link,
        content.website_tags,
        cover_image_key_frame_time=PINTEREST_COVER_FRAME_SECONDS,
    )
    if not response or response.get("status") == "skipped":
        raise RuntimeError("Pinterest is not configured (access token or board missing).")
    pin_url = str(response.get("url") or "")
    if not pin_url:
        raise RuntimeError("Pinterest did not return a video pin URL.")
    logger.info("Auto-post: published Pinterest video pin %s for %s", pin_url, product.asin)
    return pin_url


def build_youtube_short_metadata(product: AmazonProduct, content: AutoPostContent, *, website_url: str) -> Dict[str, Any]:
    """Title with #Shorts, AI description + link to the kaymio.com product page, tags."""
    metadata = generate_youtube_metadata(content.title, _summary(product))
    title = str(metadata.get("title") or content.title).strip()
    if "#shorts" not in title.lower():
        title = f"{title[:100 - len(' #Shorts')].rstrip()} #Shorts"
    tags = list(dict.fromkeys([*metadata.get("keywords", []), *content.website_tags]))[:15]
    hashtags = " ".join(f"#{tag.replace(' ', '')}" for tag in tags[:5] if tag)
    lines = [str(metadata.get("description") or content.title).strip()]
    if content.event_line:
        lines.insert(0, content.event_line)
    if website_url:
        lines.append(f"🛒 Get it here: {website_url}")
    lines.append(f"#Shorts {hashtags}".strip())
    return {"title": title, "description": "\n\n".join(lines), "tags": tags}


def publish_video_to_youtube(
    product: AmazonProduct,
    content: AutoPostContent,
    video: bytes,
    *,
    website_url: str,
) -> str:
    """Upload the video as a YouTube Short. Returns the video URL."""
    if not video:
        raise RuntimeError("The generated video file is missing; it will be generated again on retry.")
    metadata = build_youtube_short_metadata(product, content, website_url=website_url)
    response = publish_short_video(
        video,
        title=metadata["title"],
        description=metadata["description"],
        tags=metadata["tags"],
        privacy_status=config.YOUTUBE_PRIVACY_STATUS,
    )
    video_id = str(response.get("video_id") or "")
    if not video_id:
        raise RuntimeError("YouTube did not return a video id.")
    url = f"https://youtube.com/shorts/{video_id}"
    logger.info("Auto-post: published YouTube Short %s for %s", url, product.asin)
    return url
