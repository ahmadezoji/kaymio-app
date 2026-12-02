"""OpenAI helpers for copywriting and image generation."""
from __future__ import annotations

import base64
import io
import json
import logging
import math
import os
import random
import re
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import requests
from openai import OpenAI

from kaymio.utils.image_generation_config import (
    build_reference_preserving_prompt,
    get_openai_image_models,
    resolve_image_generation_choice,
)
from kaymio.utils.video_generation_config import (
    build_reference_preserving_video_prompt,
    get_openai_video_models,
    normalize_openai_video_seconds,
    resolve_video_generation_choice,
    resolve_video_size,
)

logger = logging.getLogger(__name__)

_client: OpenAI | None = None

try:  # Optional dependency
    from PIL import Image, ImageOps  # type: ignore
except ImportError:  # pragma: no cover
    Image = None  # type: ignore
    ImageOps = None  # type: ignore


def _get_client() -> OpenAI:
    global _client
    if _client is None:
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is not configured")
        _client = OpenAI(api_key=api_key)
    return _client


def _strip_code_fences(text: str) -> str:
    """Models sometimes wrap JSON in ```json ... ``` fences; return the bare JSON text."""
    stripped = (text or "").strip()
    match = re.match(r"^```[a-zA-Z0-9_-]*\s*(.*?)\s*```$", stripped, re.DOTALL)
    return match.group(1) if match else stripped


def _safe_json_loads(payload: str) -> Dict[str, str]:
    try:
        return json.loads(_strip_code_fences(payload))
    except json.JSONDecodeError:
        logger.warning("OpenAI response was not valid JSON: %s", payload)
        return {}


def _coerce_image_bytes(
    base_image: Union[bytes, bytearray, str, "Image.Image"],
) -> bytes:
    if isinstance(base_image, (bytes, bytearray)):
        return bytes(base_image)
    if isinstance(base_image, str):
        with open(base_image, "rb") as handle:
            return handle.read()
    if Image is not None and isinstance(base_image, Image.Image):
        buffer = io.BytesIO()
        base_image.save(buffer, format="PNG")
        return buffer.getvalue()
    raise TypeError("base_image must be bytes, a file path, or a PIL image")


def _detect_image_upload_meta(image_bytes: bytes, *, fallback_index: int) -> Tuple[str, str]:
    mime_type = "image/png"
    extension = "png"
    if Image is None:
        return mime_type, f"reference_{fallback_index}.{extension}"
    try:
        with Image.open(io.BytesIO(image_bytes)) as image:
            image_format = (image.format or "PNG").upper()
        mime_type = Image.MIME.get(image_format, mime_type)
        extension = "jpg" if image_format == "JPEG" else image_format.lower()
    except Exception:
        logger.debug("Unable to infer image type for OpenAI upload; defaulting to PNG.")
    return mime_type, f"reference_{fallback_index}.{extension}"


def _aspect_ratio_to_openai_size(aspect_ratio: Optional[str]) -> str:
    if not aspect_ratio or ":" not in aspect_ratio:
        return "1024x1024"
    try:
        width_raw, height_raw = aspect_ratio.split(":", 1)
        width = float(width_raw)
        height = float(height_raw)
        if width <= 0 or height <= 0:
            return "1024x1024"
        ratio = width / height
    except (TypeError, ValueError):
        return "1024x1024"
    if ratio < 0.95:
        return "1024x1536"
    if ratio > 1.05:
        return "1536x1024"
    return "1024x1024"


def _prepare_video_reference_image(
    image: Union[bytes, bytearray, str, "Image.Image"],
    *,
    size: str,
    reference_images: Optional[Sequence[Union[bytes, bytearray, str, "Image.Image"]]] = None,
) -> Tuple[bytes, str, str]:
    width_str, height_str = size.split("x", 1)
    target_size = (int(width_str), int(height_str))
    normalized_images: List[bytes] = [_coerce_image_bytes(image)]
    for reference_image in reference_images or []:
        try:
            normalized_images.append(_coerce_image_bytes(reference_image))
        except Exception:
            logger.debug("Skipping invalid OpenAI video reference image input.", exc_info=True)
            continue
        if len(normalized_images) >= 4:
            break

    image_bytes = normalized_images[0]

    if Image is None:
        return image_bytes, "input_reference.png", "image/png"

    try:
        images: List["Image.Image"] = []
        for raw_bytes in normalized_images:
            with Image.open(io.BytesIO(raw_bytes)) as source_image:
                images.append(source_image.convert("RGB"))

        if len(images) == 1:
            prepared = ImageOps.fit(images[0], target_size, method=Image.LANCZOS)
        else:
            prepared = _build_video_reference_sheet(images, target_size)

        output = io.BytesIO()
        prepared.save(output, format="JPEG", quality=92, optimize=True)
        return output.getvalue(), "input_reference.jpg", "image/jpeg"
    except Exception:
        logger.debug("Unable to normalize OpenAI video reference image; using original bytes.")
        mime_type, file_name = _detect_image_upload_meta(image_bytes, fallback_index=1)
        return image_bytes, file_name, mime_type


def _build_video_reference_sheet(
    images: Sequence["Image.Image"],
    target_size: Tuple[int, int],
) -> "Image.Image":
    width, height = target_size
    gap = max(8, min(width, height) // 60)

    if len(images) == 2:
        columns, rows = 1, 2
    else:
        columns = 2
        rows = int(math.ceil(len(images) / columns))

    canvas = Image.new("RGB", target_size, color=(248, 248, 248))
    inner_width = width - gap * (columns + 1)
    inner_height = height - gap * (rows + 1)
    tile_width = max(1, inner_width // columns)
    tile_height = max(1, inner_height // rows)

    for index, image in enumerate(images):
        row = index // columns
        col = index % columns
        tile = ImageOps.fit(image, (tile_width, tile_height), method=Image.LANCZOS)
        left = gap + col * (tile_width + gap)
        top = gap + row * (tile_height + gap)
        canvas.paste(tile, (left, top))

    return canvas


def edit_image(
    base_image: Union[bytes, bytearray, str, "Image.Image"],
    *,
    prompt: Optional[str] = None,
    context: Optional[str] = None,
    aspect_ratio: Optional[str] = None,
    output_path: Optional[str] = None,
    model: Optional[str] = None,
    reference_images: Optional[Sequence[Union[bytes, bytearray, str, "Image.Image"]]] = None,
    quality: Optional[str] = None,
    input_fidelity: Optional[str] = None,
) -> bytes:
    """Edit an image with OpenAI using the source product image as an exact reference.

    ``input_fidelity="high"`` asks the model to keep the reference's details (shape,
    labels, faces) intact; models that don't support it are retried without it.
    """

    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is not configured")

    resolved_provider, resolved_model = resolve_image_generation_choice(model or "")
    if resolved_provider != "openai" or not resolved_model:
        openai_models = get_openai_image_models()
        if not openai_models:
            raise RuntimeError("No OpenAI image model is configured")
        resolved_model = openai_models[0]

    original_bytes = _coerce_image_bytes(base_image)
    requested_quality = (quality or os.getenv("OPENAI_IMAGE_QUALITY", "medium")).strip() or "medium"
    final_prompt = build_reference_preserving_prompt(prompt or "", context=context or "")
    size = _aspect_ratio_to_openai_size(aspect_ratio)

    normalized_references: List[bytes] = [original_bytes]
    for image in reference_images or []:
        try:
            coerced = _coerce_image_bytes(image)
        except Exception:
            logger.debug("Skipping invalid OpenAI reference image input.", exc_info=True)
            continue
        if coerced:
            normalized_references.append(coerced)
        if len(normalized_references) >= 4:
            break

    files = []
    for index, image_bytes in enumerate(normalized_references, start=1):
        mime_type, file_name = _detect_image_upload_meta(image_bytes, fallback_index=index)
        files.append(("image[]", (file_name, image_bytes, mime_type)))

    request_data = {
        "model": resolved_model,
        "prompt": final_prompt,
        "size": size,
        "quality": requested_quality,
        "output_format": "png",
    }
    if input_fidelity:
        request_data["input_fidelity"] = input_fidelity

    try:
        response = requests.post(
            "https://api.openai.com/v1/images/edits",
            headers={"Authorization": f"Bearer {api_key}"},
            data=request_data,
            files=files,
            timeout=180,
        )
        if response.status_code == 400 and input_fidelity and "input_fidelity" in response.text:
            logger.warning("Model %s rejected input_fidelity; retrying without it.", resolved_model)
            request_data.pop("input_fidelity")
            response = requests.post(
                "https://api.openai.com/v1/images/edits",
                headers={"Authorization": f"Bearer {api_key}"},
                data=request_data,
                files=files,
                timeout=180,
            )
        response.raise_for_status()
    except requests.HTTPError as exc:  # pragma: no cover - network/runtime guard
        detail = ""
        try:
            detail = response.text
        except Exception:
            detail = ""
        raise RuntimeError(
            f"OpenAI image edit failed ({getattr(response, 'status_code', 'unknown')}): {detail or exc}"
        ) from exc
    except requests.RequestException as exc:  # pragma: no cover
        raise RuntimeError(f"OpenAI image edit request failed: {exc}") from exc

    try:
        payload = response.json()
    except ValueError as exc:  # pragma: no cover
        raise RuntimeError("OpenAI image edit returned invalid JSON.") from exc

    data_items = payload.get("data") or []
    if not data_items:
        raise RuntimeError("OpenAI image edit returned no image data.")
    image_base64 = str(data_items[0].get("b64_json") or "").strip()
    if not image_base64:
        raise RuntimeError("OpenAI image edit did not include a base64 image result.")

    image_bytes = base64.b64decode(image_base64)
    if output_path:
        with open(output_path, "wb") as handle:
            handle.write(image_bytes)
    return image_bytes


def generate_video_from_image(
    prompt: str,
    image: Union[bytes, bytearray, str, "Image.Image"],
    reference_images: Optional[Sequence[Union[bytes, bytearray, str, "Image.Image"]]] = None,
    duration_seconds: int = 8,
    aspect_ratio: str = "9:16",
    resolution: str = "720p",
    output_path: Optional[str] = None,
    poll_interval: float = 10.0,
    model: Optional[str] = None,
    context: Optional[str] = None,
) -> bytes:
    """Generate a video with OpenAI Sora using the product image as an input reference."""

    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is not configured")

    resolved_provider, resolved_model = resolve_video_generation_choice(model or "")
    if resolved_provider != "openai" or not resolved_model:
        video_models = get_openai_video_models()
        if not video_models:
            raise RuntimeError("No OpenAI video model is configured")
        resolved_model = video_models[0]

    size = resolve_video_size(aspect_ratio=aspect_ratio, resolution=resolution)
    normalized_seconds = normalize_openai_video_seconds(duration_seconds)
    final_prompt = build_reference_preserving_video_prompt(prompt, context=context or "")
    if reference_images:
        final_prompt = (
            f"{final_prompt} Additional reference angles are included in the uploaded reference sheet. "
            "Preserve the same product details consistently across all provided views."
        )
    reference_bytes, file_name, mime_type = _prepare_video_reference_image(
        image,
        size=size,
        reference_images=reference_images,
    )

    try:
        create_response = requests.post(
            "https://api.openai.com/v1/videos",
            headers={"Authorization": f"Bearer {api_key}"},
            data={
                "model": resolved_model,
                "prompt": final_prompt,
                "size": size,
                "seconds": str(normalized_seconds),
            },
            files={
                "input_reference": (file_name, reference_bytes, mime_type),
            },
            timeout=120,
        )
        create_response.raise_for_status()
    except requests.HTTPError as exc:  # pragma: no cover
        detail = ""
        try:
            detail = create_response.text
        except Exception:
            detail = ""
        raise RuntimeError(
            f"OpenAI video create failed ({getattr(create_response, 'status_code', 'unknown')}): {detail or exc}"
        ) from exc
    except requests.RequestException as exc:  # pragma: no cover
        raise RuntimeError(f"OpenAI video request failed: {exc}") from exc

    job_payload = create_response.json()
    video_id = str(job_payload.get("id") or "").strip()
    if not video_id:
        raise RuntimeError("OpenAI video create did not return a video id.")

    status_payload = job_payload
    while str(status_payload.get("status") or "").strip() in {"queued", "in_progress"}:
        time.sleep(max(5.0, poll_interval))
        try:
            status_response = requests.get(
                f"https://api.openai.com/v1/videos/{video_id}",
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=60,
            )
            status_response.raise_for_status()
            status_payload = status_response.json()
        except requests.RequestException as exc:  # pragma: no cover
            raise RuntimeError(f"OpenAI video polling failed: {exc}") from exc

    final_status = str(status_payload.get("status") or "").strip()
    if final_status != "completed":
        error_payload = status_payload.get("error") or {}
        error_message = error_payload.get("message") or final_status or "unknown error"
        raise RuntimeError(f"OpenAI video generation failed: {error_message}")

    try:
        content_response = requests.get(
            f"https://api.openai.com/v1/videos/{video_id}/content",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=120,
        )
        content_response.raise_for_status()
    except requests.HTTPError as exc:  # pragma: no cover
        detail = ""
        try:
            detail = content_response.text
        except Exception:
            detail = ""
        raise RuntimeError(
            f"OpenAI video download failed ({getattr(content_response, 'status_code', 'unknown')}): {detail or exc}"
        ) from exc
    except requests.RequestException as exc:  # pragma: no cover
        raise RuntimeError(f"OpenAI video download failed: {exc}") from exc

    video_bytes = content_response.content
    if output_path:
        with open(output_path, "wb") as handle:
            handle.write(video_bytes)
    return video_bytes


def generate_text(
    title: str,
    context: str = "You are a helpful assistant that extracts short product concepts.",
    user_prompt: Optional[str] = None,
    *,
    max_tokens: int = 40,
    temperature: float = 0.7,
) -> str:
    """General-purpose text generator that can adapt via the context prompt."""

    try:
        client = _get_client()
    except RuntimeError:
        logger.warning("OPENAI_API_KEY missing; unable to call generate_text.")
        return (title or "Unknown Concept").strip() or "Unknown Concept"

    try:
        request_template = user_prompt or (
            "Extract a concise concept or keyword from this product title: '{text}'. "
            "Make it short and suitable as a product name."
        )
        user_message = request_template.format(text=title)
    except Exception as exc:  # pragma: no cover - format guard
        logger.exception("generate_text prompt formatting failed: %s", exc)
        user_message = title

    try:
        response = client.chat.completions.create(
            model=os.getenv("OPENAI_TEXT_MODEL", "gpt-4o-mini"),
            messages=[
                {"role": "system", "content": context},
                {"role": "user", "content": user_message},
            ],
            max_tokens=max_tokens,
            temperature=temperature,
        )
        choice = response.choices[0].message.content if response.choices else ""
        concept = (choice or "").strip()
        concept = concept.replace('"', "").replace("'", "")
        return concept or (title or "Unknown Concept")
    except Exception as exc:  # pragma: no cover - runtime guard
        logger.exception("generate_text failed: %s", exc)
        return (title or "Unknown Concept").strip() or "Unknown Concept"


def generate_product_scene_concept(title: str, description: str) -> str:
    """Art direction for a product ad photo: the scene/use case only, never the product itself.

    Example: a shaver -> a split before/after grooming scene in a bright bathroom.
    Returns "" when OpenAI is unavailable (the generic prompt is used alone).
    """
    text = _generate_response_text(
        "You are a creative director for e-commerce ad photography. You decide the scene, "
        "setting and story that sells a product best. You never describe changes to the "
        "product itself, because the real product photo is placed into your scene unchanged.",
        (
            "Work out what this product is, who uses it and the main result it delivers. Then "
            "describe ONE photorealistic scene for its hero ad image in 2-3 sentences: the "
            "environment, props, lighting, and how people or results show the benefit. If the "
            "product has a visible transformation (e.g. shaver, cleaner, skincare, organizer), "
            "use a clear before/after composition with the product between or beside the two "
            "states. Do not mention text overlays, prices or logos, and do not alter the product.\n"
            f"Product title: {title}\nDescription: {description}"
        ),
        temperature=0.8,
        max_output_tokens=180,
    )
    return (text or "").strip()


def generate_product_marketing_bundle(
    title: str,
    summary: str,
    *,
    source_label: str = "Amazon",
    call_to_action: str = "",
    website_boost_prompt: str = "",
    include_scene_concept: bool = False,
    occasion: str = "",
) -> Dict[str, Any]:
    """All marketing copy for one product in a single request (instead of ~8 separate calls).

    Keys: store_title, instagram_caption, instagram_hashtags, tags, pinterest_title,
    pinterest_description, website_description and (optionally) scene_concept.
    Returns {} when OpenAI is unavailable or the answer isn't valid JSON; callers fill
    missing keys with the single-purpose helpers.
    """
    scene_rule = (
        '"scene_concept": 2-3 sentences describing ONE photorealistic ad scene (environment, props, '
        "lighting, people/results showing the benefit; a before/after composition if the product "
        "transforms something). Never change the product itself and never mention text or logos.\n"
        if include_scene_concept
        else ""
    )
    prompt = (
        "Return one JSON object with exactly these keys:\n"
        f'"store_title": clean store product name under 70 characters from this {source_label} listing '
        "(keep the brand, drop keyword lists, sizes and colors).\n"
        '"instagram_caption": playful, benefit-first Instagram caption with emoji dividers and short '
        "spaced lines, 500-900 characters, social proof and urgency, ending with this call to action: "
        f'"{call_to_action or "Shop via the link in bio."}". No hashtags in it.\n'
        '"instagram_hashtags": array of 12-15 short niche hashtags without the # sign.\n'
        '"tags": array of 6-8 SEO keywords for the web store and Pinterest.\n'
        '"pinterest_title": keyword-rich Pinterest title under 70 characters.\n'
        '"pinterest_description": two energetic, conversion-focused sentences.\n'
        '"website_description": store-ready product description under 180 words, plain text. '
        f"Guidance: {website_boost_prompt or 'lead with the main benefit and who it is for'}.\n"
        f"{scene_rule}"
        + (f"This is a {occasion} post: work the occasion into the caption and Pinterest copy naturally.\n"
           if occasion else "")
        + f"\nProduct title: {title}\nDetails: {summary[:1500]}"
    )
    text = _generate_response_text(
        "You are an affiliate e-commerce copywriter for Instagram, Pinterest and a web store. "
        "You answer with valid JSON only.",
        prompt,
        temperature=0.7,
        max_output_tokens=1400,
    )
    data = _safe_json_loads(text or "")
    return data if isinstance(data, dict) else {}


def rank_titles_by_appeal(titles: List[str]) -> List[int]:
    """Indices of ``titles`` ordered from most to least exciting to post. One short call.

    Returns [] when OpenAI is unavailable or the answer can't be parsed.
    """
    if not titles:
        return []
    numbered = "\n".join(f"{index}. {title[:140]}" for index, title in enumerate(titles))
    text = _generate_response_text(
        "You pick products for an affiliate Instagram shop. Favor products that are surprising, "
        "visual, useful, giftable or 'TikTok-made-me-buy-it' style; avoid boring commodities "
        "(batteries, paper towels, basic supplies).",
        "Order these products from most to least exciting to post. Reply with only a JSON array "
        f"of their numbers, e.g. [2,0,1].\n{numbered}",
        temperature=0.2,
        max_output_tokens=60,
    )
    try:
        order = json.loads(_strip_code_fences(text or ""))
        return [int(index) for index in order]
    except (ValueError, TypeError):
        return []


def generate_pinterest_title(title: str, description: str, extra_context: str = "") -> str:
    """Keyword-rich Pinterest pin title (max ~70 chars); falls back to ``title``."""
    refined = generate_text(
        f"Title: {title}\nDescription: {description}\nExtra Pinterest Context: {extra_context}",
        context=(
            "You are a Pinterest SEO copywriter. Craft concise, keyword-rich product titles "
            "that entice shoppers in under 70 characters."
        ),
        user_prompt=(
            "Generate a Pinterest-ready product title (max 70 characters) from this context:\n{text}"
        ),
    )
    if not refined or refined.lower() == "unknown concept":
        return title
    return refined


def generate_pinterest_description(title: str, description: str, extra_context: str = "") -> str:
    """Two-sentence, conversion-focused pin description; falls back to ``description``."""
    generated = generate_text(
        f"Product Title: {title}\nDescription: {description}\nExtra Pinterest Context: {extra_context}",
        context=(
            "You are an affiliate marketing copywriter who writes compelling Pinterest pin "
            "descriptions that highlight benefits, urgency, and relevance."
        ),
        user_prompt=(
            "Write a two sentence Pinterest pin description from this information. "
            "Make it descriptive, energetic, and conversion-focused:\n{text}"
        ),
        max_tokens=120,
        temperature=0.5,
    )
    if not generated or generated.lower() == "unknown concept":
        return description or "Compelling Pinterest-ready description."
    return generated


def build_website_description(title: str, base_description: str, boost_prompt: str) -> str:
    """Expand a product description into store-ready copy guided by a boost prompt."""
    if not boost_prompt:
        return base_description
    payload = (
        f"Title: {title}\nExisting Description: {base_description}\n"
        f"Boost Prompt: {boost_prompt}"
    )
    enhanced = generate_text(
        payload,
        context=(
            "You are an e-commerce copywriter. Expand concise marketing copy into "
            "a compelling store-ready product description in under 180 words."
        ),
        user_prompt=(
            "Rewrite the e-commerce product description using the boost prompt guidance:\n{text}"
        ),
        max_tokens=220,
        temperature=0.6,
    )
    return enhanced or base_description


def _generate_response_text(
    system_prompt: str,
    user_prompt: str,
    *,
    temperature: float = 0.6,
    max_output_tokens: int = 250,
) -> Optional[str]:
    """Helper to call the Responses API for free-form text outputs."""

    try:
        client = _get_client()
    except RuntimeError:
        return None

    try:
        response = client.responses.create(
            model=os.getenv("OPENAI_TEXT_MODEL", "gpt-4o-mini"),
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            input=[
                {"role": "system", "content": [{"type": "input_text", "text": system_prompt}]},
                {"role": "user", "content": [{"type": "input_text", "text": user_prompt}]},
            ],
        )
        text = getattr(response, "output_text", "")
        return text.strip() or None
    except Exception as exc:  # pragma: no cover
        logger.exception("OpenAI caption helper failed: %s", exc)
        return None


def generate_json_with_usage(
    system_prompt: str,
    user_prompt: str,
    *,
    model: str,
    max_output_tokens: int,
    temperature: float = 0.3,
) -> Tuple[Optional[Any], int, int]:
    """One Responses API call that must answer JSON.

    Returns ``(parsed_json_or_None, input_tokens, output_tokens)`` so callers can
    track cost. Never raises; ``(None, 0, 0)`` when OpenAI is unavailable.
    """
    try:
        client = _get_client()
    except RuntimeError:
        return None, 0, 0
    try:
        response = client.responses.create(
            model=model,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            input=[
                {"role": "system", "content": [{"type": "input_text", "text": system_prompt}]},
                {"role": "user", "content": [{"type": "input_text", "text": user_prompt}]},
            ],
        )
    except Exception as exc:  # pragma: no cover - network/runtime guard
        logger.exception("OpenAI JSON request failed: %s", exc)
        return None, 0, 0
    usage = getattr(response, "usage", None)
    input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
    output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
    try:
        data = json.loads(_strip_code_fences(getattr(response, "output_text", "") or ""))
    except ValueError:
        logger.warning("OpenAI JSON request returned non-JSON output.")
        data = None
    return data, input_tokens, output_tokens


def extract_concept_from_text(title: str, description: str, extra_text: str) -> Dict[str, str]:
    """Use OpenAI to polish a Pinterest-friendly title/description."""

    fallback = {
        "title": (title or "Untitled Product").strip(),
        "description": (description or """Discover why shoppers love this find.""").strip(),
    }

    try:
        client = _get_client()
    except RuntimeError:
        logger.warning("OPENAI_API_KEY missing; falling back to user-provided copy.")
        return fallback

    system_prompt = (
        "You are an affiliate marketing copywriter creating compelling Pinterest pin copy. "
        "Return strict JSON with keys 'title' and 'description'."
    )
    user_prompt = (
        "Write a 70-character Pinterest-ready title and a 2 sentence description "
        "highlighting benefits, urgency, and relevance."
    )

    content = {
        "type": "input_text",
        "text": (
            f"Title: {title}\nDescription: {description}\nExtra Pinterest Context: {extra_text}"
        ),
    }

    try:
        response = client.responses.create(
            model=os.getenv("OPENAI_TEXT_MODEL", "gpt-4o-mini"),
            temperature=0.5,
            input=[
                {"role": "system", "content": [{"type": "input_text", "text": system_prompt}]},
                {"role": "user", "content": [content, {"type": "input_text", "text": user_prompt}]},
            ],
        )
        data = _safe_json_loads(response.output_text)
    except Exception as exc:  # pragma: no cover - guard for runtime
        logger.exception("OpenAI extract_concept_from_text failed: %s", exc)
        return fallback

    return {
        "title": data.get("title", fallback["title"]),
        "description": data.get("description", fallback["description"]),
    }


def generate_tags_for_product_for_pintrest(title: str, description: str) -> List[str]:
    """Generate 6-8 Pinterest SEO tags using OpenAI."""

    try:
        client = _get_client()
    except RuntimeError:
        logger.warning("OPENAI_API_KEY missing; returning keyword fallback.")
        return [
            keyword.strip()
            for keyword in (title or "Lifestyle Find").split()
            if keyword.strip()
        ][:6]

    system_prompt = (
        "Provide a JSON array of concise Pinterest SEO tags that would help the pin rank."
    )
    prompt = f"Title: {title}\nDescription: {description}"

    try:
        response = client.responses.create(
            model=os.getenv("OPENAI_TEXT_MODEL", "gpt-4o-mini"),
            temperature=0.2,
            input=[
                {"role": "system", "content": [{"type": "input_text", "text": system_prompt}]},
                {"role": "user", "content": [{"type": "input_text", "text": prompt}]},
            ],
        )
        text = response.output_text
        tags = json.loads(_strip_code_fences(text))
        return [str(tag).strip() for tag in tags if str(tag).strip()][:8]
    except Exception as exc:  # pragma: no cover
        logger.exception("OpenAI generate_tags_for_product_for_pintrest failed: %s", exc)
        return [
            keyword.strip()
            for keyword in (title or "Lifestyle Find").split()
            if keyword.strip()
        ][:6]


def generate_caption_for_instagram(
    title: str,
    description: str,
    call_to_action: Optional[str] = None,
) -> str:
    """Compose an Instagram-friendly caption with soft CTA + emoji hooks."""

    fallback = (description or title or "Instagram caption").strip()
    prompt = (
        f"Product title: {title}\nDescription: {description}\nCTA: {call_to_action or 'Shop via the link in bio.'}\n"
        "Write a playful, benefit-first Instagram caption under 2200 characters with spaced lines."
    )
    result = _generate_response_text(
        "You write engaging Instagram captions that mix emoji dividers, social proof, and urgency.",
        prompt,
        temperature=0.7,
        max_output_tokens=300,
    )
    return result or fallback


def generate_hashtags_for_instagram(title: str, description: str) -> List[str]:
    """Return up to 15 Instagram hashtags aligned with the product angle."""

    fallback = [
        keyword.strip().lower().replace(" ", "")
        for keyword in (title or "trending find").split()
        if keyword.strip()
    ][:10]

    prompt = f"Title: {title}\nDescription: {description}\nReturn JSON array of short, niche hashtags."
    text = _generate_response_text(
        "Provide concise Instagram hashtags that can help reach shoppers.",
        prompt,
        temperature=0.4,
        max_output_tokens=200,
    )
    if not text:
        return fallback

    try:
        tags = json.loads(_strip_code_fences(text))
        return [str(tag).strip().lstrip("#") for tag in tags if str(tag).strip()][:15]
    except json.JSONDecodeError:
        logger.warning("Instagram hashtags response was not JSON: %s", text)
        return fallback


def generate_caption_for_tiktok(title: str, description: str) -> str:
    """Generate a punchy TikTok caption focusing on hooks and CTA."""

    fallback = (description or title or "TikTok caption").strip()
    prompt = (
        f"Product title: {title}\nDescription: {description}\n"
        "Write a short TikTok caption (<150 chars) with a hook + CTA."
    )
    result = _generate_response_text(
        "You craft Gen Z friendly TikTok captions with emoji hooks and urgency.",
        prompt,
        temperature=0.8,
        max_output_tokens=120,
    )
    return result or fallback


def generate_hashtags_for_tiktok(title: str, description: str) -> List[str]:
    """Return hashtag set optimized for TikTok search trends."""

    fallback = [
        keyword.strip().lower().replace(" ", "")
        for keyword in (title or "viral find").split()
        if keyword.strip()
    ][:6]

    prompt = f"Title: {title}\nDescription: {description}\nReturn JSON array of TikTok hashtags."
    text = _generate_response_text(
        "Provide discoverable TikTok hashtags mixing niche + broad search terms.",
        prompt,
        temperature=0.5,
        max_output_tokens=150,
    )
    if not text:
        return fallback
    try:
        tags = json.loads(_strip_code_fences(text))
        return [str(tag).strip().lstrip("#") for tag in tags if str(tag).strip()][:10]
    except json.JSONDecodeError:
        logger.warning("TikTok hashtags were not JSON: %s", text)
        return fallback


def generate_youtube_metadata(title: str, description: str) -> Dict[str, str]:
    """Produce title/description/keyword block tailored for YouTube Shorts."""

    fallback = {
        "title": (title or "Untitled Short").strip()[:100],
        "description": (description or "Discover why creators love this find.").strip(),
        "keywords": [
            keyword.strip()
            for keyword in (title or "shorts find").split()
            if keyword.strip()
        ][:8],
    }

    prompt = (
        "Return JSON with keys title, description, keywords. Title < 100 chars, description < 500 chars. "
        f"Product title: {title}\nDescription: {description}\nFocus on YouTube Shorts shoppers."
    )
    text = _generate_response_text(
        "You create compelling metadata for YouTube Shorts and return strict JSON.",
        prompt,
        temperature=0.4,
        max_output_tokens=300,
    )
    if not text:
        return fallback

    try:
        data = json.loads(_strip_code_fences(text))
    except json.JSONDecodeError:
        logger.warning("YouTube metadata response not JSON: %s", text)
        return fallback

    return {
        "title": (data.get("title") or fallback["title"]).strip()[:100],
        "description": (data.get("description") or fallback["description"]).strip(),
        "keywords": [
            str(item).strip()
            for item in data.get("keywords", fallback["keywords"])
            if str(item).strip()
        ][:12],
    }


def generate_story_cta_text(product_title: str = "", description: str = "", caption: str = "") -> Dict[str, str]:
    """Produce compact CTA copy suitable for a visual story overlay."""

    source_text = " ".join(part.strip() for part in (product_title, caption, description) if part and part.strip())
    cleaned_source = source_text.strip()
    words = [word.strip(".,!?:;\"'()[]{}") for word in cleaned_source.split() if word.strip()]
    strong_words = [word for word in words if len(word) > 3][:4]
    keyword_phrase = " ".join(strong_words[:2]).strip()
    fallback_title = keyword_phrase.title() if keyword_phrase else "Style Worth Saving"
    fallback_body = "Find it in our bio."

    prompt = (
        "Return strict JSON with keys headline and body. "
        "Write premium, catchy CTA overlay copy for an Instagram story selling a product. "
        "Do not repeat the input wording or end with generic words like upgrade, product, item, deal, style unless absolutely necessary. "
        "Extract the product category, mood, benefit, or transformation and write fresh marketing copy. "
        "Headline rules: max 4 words, 2-4 words preferred, punchy, stylish, product-aware, no punctuation unless essential. "
        "Body rules: max 8 words, action-oriented, short, human. "
        "If you reference next step, direct users to bio or website, not a story tap. "
        "Do not use hashtags. Do not use quotation marks. Do not mention Instagram. "
        "Avoid generic lines like Discover this product or Elevate Your Wardrobe.\n"
        f"Product title: {product_title}\n"
        f"Caption: {caption}\n"
        f"Product description: {description}"
    )
    text = _generate_response_text(
        "You write short, high-performing CTA copy for story overlays. "
        "Your copy must feel like ad creative, not a summary. "
        "Every headline should feel category-specific and visually distinctive.",
        prompt,
        temperature=0.95,
        max_output_tokens=90,
    )
    if not text:
        return {"headline": fallback_title, "body": fallback_body}

    data = _safe_json_loads(text)
    headline = str(data.get("headline") or fallback_title).strip().replace('"', "")
    body = str(data.get("body") or fallback_body).strip().replace('"', "")
    if headline.lower() in cleaned_source.lower():
        headline = fallback_title
    if body.lower() in cleaned_source.lower():
        body = fallback_body
    return {
        "headline": " ".join(headline.split()[:4]) or fallback_title,
        "body": " ".join(body.split()[:8]) or fallback_body,
    }


def generate_instagram_comment_acknowledgement(
    product_title: str = "",
    *,
    trigger_text: str = "",
) -> str:
    """Generate a short public reply telling the commenter to check DM."""

    fallback_options = [
        "Thanks for your comment. I just sent the product info in DM.",
        "Thanks. The product link and details are in your DM now.",
        "Appreciate your comment. Check your DM for the product details.",
        "Thanks for commenting. I sent the link and product info by DM.",
        "Got it. The product details are waiting in your DM.",
    ]
    fallback_text = random.choice(fallback_options)
    system_prompt = (
        "Write one short public Instagram comment reply. "
        "Goal: thank the commenter and say the product details or link have been sent by direct message. "
        "Keep it friendly, natural, and under 18 words. "
        "Do not use hashtags, emojis, markdown, or quotation marks. "
        "Return plain text only."
    )
    user_prompt = (
        f"Product title: {product_title or 'Unknown product'}\n"
        f"Trigger keyword: {trigger_text or 'buy'}\n"
        "Create one varied acknowledgement comment."
    )
    text = _generate_response_text(
        system_prompt,
        user_prompt,
        temperature=0.95,
        max_output_tokens=80,
    )
    if not text:
        return fallback_text

    cleaned = " ".join(str(text).replace("\n", " ").replace('"', "").split()).strip()
    if not cleaned:
        return fallback_text
    if len(cleaned) > 180:
        cleaned = cleaned[:177].rstrip(" ,.!?;:") + "..."
    return cleaned


def find_nearest_category(title, categories):
    try:
        try:
            client = _get_client()
        except RuntimeError:
            return None
        if categories and isinstance(categories[0], dict):
            category_pairs = [
                f"{cat['name']} (id: {cat['id']})" for cat in categories]
        else:
            category_pairs = [
                f"{name} (id: {cat_id})" for name, cat_id in categories]
        prompt = (
            f"Given the following product title: '{title}', "
            f"determine the most relevant sub category from this list: {', '.join(category_pairs)}. "
            f"Return only the related sub category id."
        )
        response = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": "You are a helpful assistant that matches product titles to categories."},
                {"role": "user", "content": prompt}
            ],
            max_tokens=60,
            temperature=0.7,
            stop=["\n"]
        )
        category_id = response.choices[0].message.content.strip()
        if not category_id.isdigit():
            category_id = '14'  # Default to 'Health and beauty' if invalid
        return category_id
    except Exception as e:
        print(f"Error finding nearest category: {e}")
        return None
