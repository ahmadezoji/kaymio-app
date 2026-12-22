"""Creative brief for the AI product video: why should a viewer care?

One cheap text-AI call turns the product details (title, description, features,
price, Smart Discovery why/problem/hook) into a short-form ad concept: who it is
for, the pain point, the payoff, a 3-shot storyboard (hook/problem -> product
solving it -> result) and two short on-screen texts. The video model gets the
storyboard; the app draws the texts itself (video models misspell text).
Stored on the candidate, so retries reuse it.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, List

from kaymio.features.auto_post.content import AutoPostContent
from kaymio.config import INSTAGRAM_COMMENT_REPLY_DISPLAY_TRIGGER
from kaymio.integrations.amazon.amazon_crawler import AmazonProduct
from kaymio.utils.openai_helper import _generate_response_text, _strip_code_fences

logger = logging.getLogger(__name__)

HOOK_MAX_WORDS = 7
END_MAX_WORDS = 7

SYSTEM_PROMPT = (
    "You are a direct-response creative director for TikTok, Instagram Reels and YouTube Shorts. "
    "You turn a product into a short video concept that stops the scroll in the first second and makes "
    "the benefit obvious without any words. You answer with JSON only."
)


def _product_facts(product: AmazonProduct, content: AutoPostContent) -> str:
    discovery = content.discovery or {}
    lines = [f"Product: {content.title}", f"Marketplace title: {product.title[:200]}"]
    if product.price:
        lines.append(f"Price: {product.price}")
    if product.category:
        lines.append(f"Category: {product.category}")
    if product.bullets:
        lines.append("Features: " + " | ".join(b[:160] for b in product.bullets[:5]))
    if product.description:
        lines.append(f"Description: {product.description[:600]}")
    for key, label in (("why", "Why it is special"), ("problem", "Problem it solves"), ("hook", "Suggested hook")):
        if discovery.get(key):
            lines.append(f"{label}: {discovery[key]}")
    if content.event_name:
        lines.append(f"Shopping event now: {content.event_name}")
    return "\n".join(lines)


def _request_concept(product: AmazonProduct, content: AutoPostContent, seconds: int) -> Dict[str, Any]:
    payoff_start = max(2, seconds - 2)
    prompt = (
        f"{_product_facts(product, content)}\n\n"
        f"Plan a {seconds}-second vertical product ad. Rules:\n"
        "- Lead with the viewer's problem or desire, not the product. Show the payoff, not just usage.\n"
        f"- Exactly 3 shots: 0-2s hook (the problem/frustration or a surprising moment), "
        f"2-{payoff_start}s the product solving it in a real setting, {payoff_start}-{seconds}s the result "
        "(relief, delight, before/after) ending on a clean hero shot of the product.\n"
        "- Visual only: people only as hands, arms or from behind (no faces), so show feelings through actions "
        "and situations (e.g. a dripping leak, a spill, a frustrated hand), not expressions. "
        "No on-screen text, no logos.\n"
        "- Each shot is one concrete, filmable moment a video model can render in 2-4 seconds.\n"
        "- Keep the real product exactly as it is; never invent features it does not have.\n"
        f"- hook_text: max {HOOK_MAX_WORDS} words, a scroll-stopping line that names the problem or a bold "
        "promise (plain English, no emoji, no hashtags).\n"
        f"- end_text: max {END_MAX_WORDS} words, the payoff; must not repeat hook_text (plain English, no emoji).\n"
        'Reply with JSON: {"audience":"","pain_point":"","key_benefit":"",'
        '"shots":[{"time":"0-2s","visual":""},{"time":"","visual":""},{"time":"","visual":""}],'
        '"hook_text":"","end_text":""}'
    )
    text = _generate_response_text(SYSTEM_PROMPT, prompt, temperature=0.7, max_output_tokens=500)
    if not text:
        return {}
    try:
        data = json.loads(_strip_code_fences(text))
    except json.JSONDecodeError:
        logger.warning("Video concept answer was not JSON: %s", text[:300])
        return {}
    return data if isinstance(data, dict) else {}


def _clean(text: Any, limit: int = 200) -> str:
    return str(text or "").strip().rstrip(".!?;:, ")[:limit]


def _words(text: Any, limit: int) -> str:
    words = str(text or "").replace("\n", " ").split()
    return " ".join(words[:limit]).strip(" .,;:-")


def _fallback_concept(product: AmazonProduct, content: AutoPostContent, seconds: int) -> Dict[str, Any]:
    discovery = content.discovery or {}
    benefit = discovery.get("why") or (product.bullets[0] if product.bullets else content.title)
    return {
        "audience": "",
        "pain_point": discovery.get("problem") or "",
        "key_benefit": benefit,
        "shots": [],
        "hook_text": _words(discovery.get("hook") or discovery.get("problem") or content.title, HOOK_MAX_WORDS),
        "end_text": _words(benefit, END_MAX_WORDS),
    }


def build_video_concept(product: AmazonProduct, content: AutoPostContent, seconds: int) -> Dict[str, Any]:
    data = _request_concept(product, content, seconds) or _fallback_concept(product, content, seconds)
    shots: List[Dict[str, str]] = []
    for shot in data.get("shots") or []:
        if isinstance(shot, dict) and str(shot.get("visual") or "").strip():
            shots.append({"time": str(shot.get("time") or "").strip(), "visual": str(shot["visual"]).strip()[:400]})
    return {
        "audience": _clean(data.get("audience")),
        "pain_point": _clean(data.get("pain_point")),
        "key_benefit": _clean(data.get("key_benefit")),
        "shots": shots[:3],
        "hook_text": _words(data.get("hook_text"), HOOK_MAX_WORDS),
        "end_text": _words(data.get("end_text"), END_MAX_WORDS),
        "cta_text": cta_text(),
    }


PLATFORM_INSTAGRAM, PLATFORM_PINTEREST, PLATFORM_YOUTUBE = "instagram", "pinterest", "youtube"


def cta_text(platform: str = PLATFORM_INSTAGRAM) -> str:
    """Closing call to action that works on that platform (the comment auto-reply is Instagram only)."""
    if platform == PLATFORM_PINTEREST:
        return "Tap the pin to shop"
    if platform == PLATFORM_YOUTUBE:
        return "Link in the description"
    trigger = str(INSTAGRAM_COMMENT_REPLY_DISPLAY_TRIGGER or "buy").strip().upper()
    return f'Comment "{trigger}" for the link'


def build_video_prompt(concept: Dict[str, Any], *, title: str, seconds: int, creative_direction: str) -> str:
    """Storyboard-driven prompt for the video model (no on-screen text: the app adds it)."""
    parts = [
        f"{seconds}-second vertical 9:16 short-form ad for {title}.",
        creative_direction,
    ]
    if concept.get("audience"):
        parts.append(f"Viewer: {concept['audience']}.")
    if concept.get("pain_point"):
        parts.append(f"Their problem: {concept['pain_point']}.")
    if concept.get("key_benefit"):
        parts.append(f"Make this benefit obvious visually: {concept['key_benefit']}.")
    if concept.get("shots"):
        parts.append("Shots: " + " ".join(f"[{s['time']}] {s['visual']}" for s in concept["shots"]))
    parts.append(
        "The product must stay exactly the same real item as in the reference image: same shape, colors, "
        "materials, print and details; never redesign it. No on-screen text, subtitles, logos or watermarks; "
        "keep the top 20% and bottom 25% of the frame free of key action."
    )
    return "\n".join(part for part in parts if part)


def describe_concept(concept: Dict[str, Any]) -> str:
    """Short plain-text summary for Telegram."""
    lines = []
    if concept.get("hook_text"):
        lines.append(f"Opening text: “{concept['hook_text']}”")
    if concept.get("pain_point"):
        lines.append(f"Problem: {concept['pain_point']}")
    if concept.get("key_benefit"):
        lines.append(f"Benefit: {concept['key_benefit']}")
    for shot in concept.get("shots") or []:
        lines.append(f"• {shot['time']}: {shot['visual'][:140]}")
    if concept.get("end_text"):
        lines.append(f"Closing text: “{concept['end_text']}” + the platform's call to action")
    return "\n".join(lines)
