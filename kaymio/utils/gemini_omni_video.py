"""Product video generation with Google's Gemini Omni Flash (Interactions API).

Veo 3.1 Preview was shut down in the Gemini API on 2026-10-22 and OpenAI's Sora
API on 2026-09-24; Gemini Omni Flash (``gemini-omni-1.2-flash``) is Google's
replacement for API-key (Gemini Developer API) users. Plain REST, so it does not
depend on google-genai SDK changes.

Request: POST /v1beta/interactions with the product image first, then the text
prompt, and ``response_format`` = video (aspect ratio, resolution, duration).
The video comes back inline (base64) or as a file URI to download.
"""
from __future__ import annotations

import base64
import io
import logging
import os
import time
from typing import Any, Dict, Iterator, Optional

import requests

logger = logging.getLogger(__name__)

API_BASE = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_MODEL = "gemini-omni-1.2-flash"
RESOLUTIONS = ("360p", "720p", "1080p", "4k")
MIN_SECONDS, MAX_SECONDS = 3, 15
REQUEST_TIMEOUT_SECONDS = int(os.getenv("GEMINI_OMNI_VIDEO_TIMEOUT_SECONDS", "900"))
POLL_SECONDS = 10
POLL_LIMIT_SECONDS = 1200


def is_omni_model(model: str) -> bool:
    return str(model or "").strip().startswith("gemini-omni")


def _api_key() -> str:
    key = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GOOGLE_API_KEY or GEMINI_API_KEY is required for Gemini video generation.")
    return key


def _jpeg(image_bytes: bytes) -> bytes:
    """Re-encode as a compact JPEG (max 1280 px) to keep the request small."""
    try:
        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as img:
            img = img.convert("RGB")
            img.thumbnail((1280, 1280))
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=88, optimize=True)
            return out.getvalue()
    except Exception:
        return image_bytes


def _walk(node: Any) -> Iterator[Dict[str, Any]]:
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


def _find_video(payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    for node in _walk(payload.get("steps") or payload.get("outputs") or payload):
        if node.get("type") == "video" and (node.get("data") or node.get("uri")):
            return node
    return None


def _error_text(payload: Dict[str, Any]) -> str:
    errors = payload.get("errors") or payload.get("error")
    if isinstance(errors, list):
        errors = "; ".join(str(e.get("message") if isinstance(e, dict) else e) for e in errors)
    elif isinstance(errors, dict):
        errors = errors.get("message") or str(errors)
    return str(errors or payload.get("status") or "no video in the response")


def _download(uri: str, key: str) -> bytes:
    url = uri if uri.startswith("http") else f"{API_BASE}/{uri.lstrip('/')}"
    if "/files/" in url and ":download" not in url:
        url = f"{url}:download?alt=media"
    response = requests.get(url, headers={"x-goog-api-key": key}, timeout=300, allow_redirects=True)
    if response.status_code >= 400:
        raise RuntimeError(f"Gemini video download failed ({response.status_code}): {response.text[:300]}")
    return response.content


def generate_video(
    *,
    prompt: str,
    image: bytes,
    duration_seconds: int = 8,
    aspect_ratio: str = "9:16",
    resolution: str = "720p",
    model: str = DEFAULT_MODEL,
) -> bytes:
    """Image-to-video with Gemini Omni Flash; returns MP4 bytes."""
    key = _api_key()
    seconds = max(MIN_SECONDS, min(MAX_SECONDS, int(duration_seconds or 8)))
    body = {
        "model": model or DEFAULT_MODEL,
        "input": [
            {"type": "image", "data": base64.b64encode(_jpeg(image)).decode("ascii"), "mime_type": "image/jpeg"},
            {"type": "text", "text": prompt},
        ],
        "response_format": {
            "type": "video",
            "aspect_ratio": "9:16" if aspect_ratio == "9:16" else "16:9",
            "resolution": resolution if resolution in RESOLUTIONS else "720p",
            "duration": f"{seconds}s",
        },
    }
    headers = {"x-goog-api-key": key, "Content-Type": "application/json"}
    logger.info("Gemini Omni video: %s, %ss, %s", body["model"], seconds, body["response_format"]["resolution"])
    response = requests.post(f"{API_BASE}/interactions", headers=headers, json=body, timeout=REQUEST_TIMEOUT_SECONDS)
    if response.status_code >= 400:
        raise RuntimeError(f"Gemini video request failed ({response.status_code}): {response.text[:500]}")
    payload = response.json()

    # Normally finished in the same call; poll if the API answers with a running interaction.
    deadline = time.time() + POLL_LIMIT_SECONDS
    while _find_video(payload) is None and str(payload.get("status") or "").lower() in {"in_progress", "queued", "running"}:
        if time.time() > deadline or not payload.get("id"):
            break
        time.sleep(POLL_SECONDS)
        poll = requests.get(f"{API_BASE}/interactions/{payload['id']}", headers=headers, timeout=60)
        if poll.status_code >= 400:
            raise RuntimeError(f"Gemini video status check failed ({poll.status_code}): {poll.text[:300]}")
        payload = poll.json()

    video = _find_video(payload)
    if video is None:
        raise RuntimeError(f"Gemini video generation failed: {_error_text(payload)[:500]}")
    if video.get("data"):
        return base64.b64decode(video["data"])
    return _download(str(video["uri"]), key)
