"""Environment defaults for the Amazon -> Telegram approval -> website + Instagram task.

Enabled/time/image count/rating thresholds/source lists can be overridden at
runtime from the Automation page; the rest are deployment-level settings.
"""
from __future__ import annotations

import os
import re
from typing import List

from kaymio.config import TRUTHY_VALUES

TASK_KEY = "instagram_auto_post"

DEFAULT_SOURCE_URLS = (
    "https://www.amazon.com/gp/movers-and-shakers",
    "https://www.amazon.com/gp/new-releases",
    "https://www.amazon.com/gp/bestsellers",
)

ENABLED = os.getenv("INSTAGRAM_AUTO_POST_ENABLED", "0").lower() in TRUTHY_VALUES
RUN_TIME = os.getenv("INSTAGRAM_AUTO_POST_TIME", "10:00")
IMAGE_COUNT = int(os.getenv("INSTAGRAM_AUTO_POST_IMAGE_COUNT", "5"))
MIN_RATING = float(os.getenv("AMAZON_TRENDING_MIN_RATING", "4.3"))
MIN_REVIEWS = int(os.getenv("AMAZON_TRENDING_MIN_REVIEWS", "100"))
SOURCE_URLS = os.getenv("AMAZON_TRENDING_SOURCE_URLS", ",".join(DEFAULT_SOURCE_URLS))

# How many products to send to Telegram per run (each is approved separately).
SUGGESTIONS_PER_RUN = int(os.getenv("INSTAGRAM_AUTO_POST_SUGGESTIONS_PER_RUN", "3"))
# Amazon lists crawled per run; the list order rotates daily so different niches lead.
LISTS_PER_RUN = int(os.getenv("AMAZON_TRENDING_LISTS_PER_RUN", "3"))
# Schedule: run every N days and/or only on some weekdays (e.g. "mon,thu"); editable in the UI.
EVERY_DAYS = int(os.getenv("INSTAGRAM_AUTO_POST_EVERY_DAYS", "1"))
WEEKDAYS = os.getenv("INSTAGRAM_AUTO_POST_WEEKDAYS", "")

# Upper bound on product pages crawled per run (each is one Crawl4AI request).
MAX_DETAIL_FETCHES = int(os.getenv("AMAZON_TRENDING_MAX_DETAIL_FETCHES", "5"))
# Fill gaps (missing price/images) from the Canopy API when CANOPY_API_KEY is set.
CANOPY_FALLBACK = os.getenv("AMAZON_PRODUCT_CANOPY_FALLBACK", "1").lower() in TRUTHY_VALUES

APPROVAL_TIMEOUT_HOURS = float(os.getenv("INSTAGRAM_AUTO_POST_APPROVAL_TIMEOUT_HOURS", "24"))
CAPTION_CTA = os.getenv("INSTAGRAM_AUTO_POST_CAPTION_CTA", "").strip()
WEBSITE_BOOST_PROMPT = os.getenv(
    "INSTAGRAM_AUTO_POST_WEBSITE_BOOST_PROMPT",
    "Lead with the main benefit, say who it is for, and mention it is trending on Amazon.",
).strip()

# Instagram feed portrait size; product photos are padded (never cropped) to fit.
FEED_IMAGE_SIZE = (1080, 1350)

# AI hero image generated from the product's primary photo after Telegram approval.
# It leads the Instagram carousel and is the only image pinned to Pinterest; the
# website product keeps the original Amazon images.
AI_IMAGE_ENABLED = os.getenv("INSTAGRAM_AUTO_POST_AI_IMAGE_ENABLED", "1").lower() in TRUTHY_VALUES
DEFAULT_AI_IMAGE_PROMPT = (
    "Place the EXACT product from the reference photo into a new, scroll-stopping scene. "
    "The product itself must stay identical to the original photo: same shape, proportions, "
    "angle, colors, materials, buttons, labels, logos and packaging. Do not redraw, restyle, "
    "resize unevenly, add effects, glow, reflections, or any changes to the product or its front "
    "face. Only change the environment around it: background, surfaces, props, lighting, and "
    "people or results that show the product's benefit in real use. Keep the product sharp, fully "
    "visible and centered with generous space above and below it. Photorealistic, premium "
    "advertising photography. No text, captions, prices, watermarks or extra logos."
)
# Empty values in .env fall back to the defaults.
AI_IMAGE_MODEL = os.getenv("INSTAGRAM_AUTO_POST_AI_IMAGE_MODEL", "").strip() or "gpt-image-2"
AI_IMAGE_PROMPT = os.getenv("INSTAGRAM_AUTO_POST_AI_IMAGE_PROMPT", "").strip() or DEFAULT_AI_IMAGE_PROMPT
# "medium" keeps the per-image cost low; "high" costs roughly 3-4x more.
AI_IMAGE_QUALITY = os.getenv("INSTAGRAM_AUTO_POST_AI_IMAGE_QUALITY", "").strip() or "medium"
# "high" asks OpenAI to preserve the reference product's details as closely as possible.
AI_IMAGE_INPUT_FIDELITY = os.getenv("INSTAGRAM_AUTO_POST_AI_IMAGE_INPUT_FIDELITY", "").strip() or "high"
# 2:3 portrait suits Pinterest; Instagram gets a centered 4:5 crop of the same image.
AI_IMAGE_ASPECT_RATIO = "2:3"
PINTEREST_IMAGE_SIZE = (1000, 1500)
PINTEREST_ENABLED = os.getenv("INSTAGRAM_AUTO_POST_PINTEREST_ENABLED", "1").lower() in TRUTHY_VALUES
INSTAGRAM_CAROUSEL_MAX_ITEMS = 10


def split_source_urls(raw: str) -> List[str]:
    return [url for url in (part.strip() for part in re.split(r"[\s,]+", raw or "")) if url]

# AI product video, generated after Telegram approval only when "Generate AI video"
# is ticked. Published as an Instagram Reel and a Pinterest video pin, in addition
# to the carousel and image pin. The original product photo is the first frame.
AI_VIDEO_ENABLED = os.getenv("INSTAGRAM_AUTO_POST_AI_VIDEO_ENABLED", "1").lower() in TRUTHY_VALUES
# Google Gemini Omni Flash (needs GOOGLE_API_KEY with AI Studio credits). OpenAI Sora
# (API shut down 2026-09-24) and Veo 3.1 Preview in the Gemini API (shut down
# 2026-10-22) are gone, so any other name (e.g. an old "sora-2") falls back to it.
DEFAULT_AI_VIDEO_MODEL = "gemini-omni-1.2-flash"
_configured_video_model = os.getenv("INSTAGRAM_AUTO_POST_AI_VIDEO_MODEL", "").strip()
AI_VIDEO_MODEL = (
    _configured_video_model if _configured_video_model.startswith("gemini-omni") else DEFAULT_AI_VIDEO_MODEL
)
# Omni Flash makes 3-15 second videos (about $0.07 per second at 720p).
AI_VIDEO_SECONDS = int(os.getenv("INSTAGRAM_AUTO_POST_AI_VIDEO_SECONDS", "") or 8)
# 360p, 720p (default), 1080p or 4k (the last two are upscaled).
AI_VIDEO_RESOLUTION = os.getenv("INSTAGRAM_AUTO_POST_AI_VIDEO_RESOLUTION", "").strip() or "720p"
# Visual style only; the story (problem -> solution -> payoff) comes from the AI video concept.
DEFAULT_AI_VIDEO_PROMPT = (
    "Style: realistic, premium commercial look, bright natural lighting, smooth dynamic camera moves "
    "(push-in, orbit, close-ups on the key detail), fast upbeat pacing with a clear cut between shots. "
    "People appear only as hands, arms or from behind, never faces."
)
AI_VIDEO_PROMPT = os.getenv("INSTAGRAM_AUTO_POST_AI_VIDEO_PROMPT", "").strip() or DEFAULT_AI_VIDEO_PROMPT
# The AI video is also uploaded as a YouTube Short (needs the YouTube account connected in the app).
YOUTUBE_SHORTS_ENABLED = os.getenv("INSTAGRAM_AUTO_POST_YOUTUBE_SHORTS_ENABLED", "1").lower() in TRUTHY_VALUES
YOUTUBE_PRIVACY_STATUS = os.getenv("INSTAGRAM_AUTO_POST_YOUTUBE_PRIVACY", "").strip() or "public"
# Headline texts drawn on the AI video by the app (opening hook + closing benefit + "comment" CTA).
AI_VIDEO_TEXT_OVERLAY = os.getenv("INSTAGRAM_AUTO_POST_AI_VIDEO_TEXT_OVERLAY", "1").lower() in TRUTHY_VALUES
