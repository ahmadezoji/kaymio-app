"""Burn short headline texts into a vertical video (ffmpeg + Pillow).

The hook text shows near the top during the first seconds; the closing text and
CTA show in the last seconds. Both sit inside the Reels/Shorts safe area (clear of
the top bar and the caption/buttons at the bottom). Text is rendered with Pillow,
so spelling is exact. Returns the original bytes unchanged if ffmpeg is missing
or anything fails: a video without text is better than no video.
"""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

logger = logging.getLogger(__name__)

FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "DejaVuSans-Bold.ttf",
    "Arial Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
)
HOOK_TOP_RATIO = 0.13      # below the Reels top bar
END_TOP_RATIO = 0.13       # closing line at the top too: the product hero shot is mid-frame
CTA_TOP_RATIO = 0.72       # above the Reels caption / buttons area
HOOK_SECONDS = (0.15, 2.8)
END_SECONDS = 2.8          # last N seconds
FFMPEG_TIMEOUT_SECONDS = 180


def ffmpeg_available() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _font(size: int) -> ImageFont.ImageFont:
    for name in FONT_CANDIDATES:
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    return ImageFont.load_default(size=size)


def _wrap(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_width: int) -> List[str]:
    lines: List[str] = []
    current = ""
    for word in text.split():
        trial = f"{current} {word}".strip()
        if draw.textlength(trial, font=font) <= max_width or not current:
            current = trial
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines[:3]


def render_text_card(size: Tuple[int, int], blocks: List[Tuple[str, float, Tuple[int, int, int, int]]], top_ratio: float) -> Image.Image:
    """Transparent full-frame PNG with stacked rounded text boxes.

    ``blocks``: (text, font size as a fraction of the width, box RGBA colour).
    """
    width, height = size
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    y = int(height * top_ratio)
    for text, size_ratio, box_color in blocks:
        if not text:
            continue
        font = _font(max(18, int(width * size_ratio)))
        pad_x, pad_y = int(width * 0.045), int(width * 0.03)
        lines = _wrap(draw, text, font, int(width * 0.84) - 2 * pad_x)
        line_height = int(font.size * 1.22)
        box_w = int(max(draw.textlength(line, font=font) for line in lines)) + 2 * pad_x
        box_h = line_height * len(lines) + 2 * pad_y
        x0 = (width - box_w) // 2
        draw.rounded_rectangle((x0, y, x0 + box_w, y + box_h), radius=int(width * 0.035), fill=box_color)
        for index, line in enumerate(lines):
            line_w = draw.textlength(line, font=font)
            draw.text(
                ((width - line_w) / 2, y + pad_y + index * line_height),
                line,
                font=font,
                fill=(255, 255, 255, 255),
            )
        y += box_h + int(width * 0.025)
    return image


def _probe(path: Path) -> Tuple[int, int, float]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height:format=duration", "-of", "json", str(path)],
        capture_output=True, text=True, timeout=30, check=True,
    ).stdout
    info = json.loads(out)
    stream = (info.get("streams") or [{}])[0]
    return int(stream["width"]), int(stream["height"]), float(info["format"]["duration"])


def add_text_overlays(video: bytes, *, hook_text: str = "", end_text: str = "", cta_text: str = "") -> bytes:
    if not (hook_text or end_text or cta_text):
        return video
    if not ffmpeg_available():
        logger.warning("ffmpeg is not installed; publishing the video without on-screen text.")
        return video
    try:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source, output = folder / "in.mp4", folder / "out.mp4"
            source.write_bytes(video)
            width, height, duration = _probe(source)
            dark = (0, 0, 0, 165)
            accent = (220, 38, 38, 235)
            inputs: List[str] = []
            filters: List[str] = []
            last = "[0:v]"
            index = 1
            if hook_text:
                render_text_card((width, height), [(hook_text, 0.072, dark)], HOOK_TOP_RATIO).save(folder / "hook.png")
                inputs += ["-loop", "1", "-i", str(folder / "hook.png")]
                start, end = HOOK_SECONDS
                filters.append(
                    f"[{index}:v]format=rgba,fade=t=in:st={start}:d=0.25:alpha=1,"
                    f"fade=t=out:st={end - 0.3}:d=0.3:alpha=1[h];"
                    f"{last}[h]overlay=0:0:shortest=1:enable='between(t,{start},{end})'[v{index}]"
                )
                last, index = f"[v{index}]", index + 1
            if end_text or cta_text:
                card = render_text_card((width, height), [(end_text, 0.066, dark)], END_TOP_RATIO)
                card.alpha_composite(render_text_card((width, height), [(cta_text, 0.05, accent)], CTA_TOP_RATIO))
                card.save(folder / "end.png")
                inputs += ["-loop", "1", "-i", str(folder / "end.png")]
                start = max(0.0, duration - END_SECONDS)
                filters.append(
                    f"[{index}:v]format=rgba,fade=t=in:st={start:.2f}:d=0.3:alpha=1[e];"
                    f"{last}[e]overlay=0:0:shortest=1:enable='gte(t,{start:.2f})'[v{index}]"
                )
                last = f"[v{index}]"
            command = [
                "ffmpeg", "-y", "-v", "error", "-i", str(source), *inputs,
                "-filter_complex", ";".join(filters),
                "-map", last, "-map", "0:a?",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                "-c:a", "copy", "-movflags", "+faststart", "-t", f"{duration:.3f}",
                str(output),
            ]
            subprocess.run(command, capture_output=True, text=True, timeout=FFMPEG_TIMEOUT_SECONDS, check=True)
            result = output.read_bytes()
            return result if result else video
    except subprocess.CalledProcessError as exc:
        logger.warning("Adding text to the video failed; using it without text: %s", (exc.stderr or "")[-500:])
    except Exception:
        logger.exception("Adding text to the video failed; using it without text.")
    return video
