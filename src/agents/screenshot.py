"""Screenshot capture, Set-of-Mark annotation, and downsampling.

For each step we capture the viewport, overlay numbered bounding boxes on
the elements the planner can act on, and downsample to keep token costs
predictable. Saved to disk; the file path is the only thing carried in
the JSONB step trace.
"""

from __future__ import annotations

import base64
import io
import logging
from pathlib import Path
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

from .dom_extractor import PageElement, PageObservation

logger = logging.getLogger(__name__)


# Color palette for box outlines — rotates so adjacent indices contrast
_PALETTE = [
    (255, 0, 0),     # red
    (0, 128, 255),   # blue
    (0, 200, 0),     # green
    (255, 128, 0),   # orange
    (180, 0, 200),   # purple
    (0, 180, 180),   # teal
]


def _load_font(size: int = 14) -> ImageFont.ImageFont:
    """Try to load a TrueType font; fall back to PIL default."""
    for name in ("arial.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size=size)
        except Exception:
            continue
    return ImageFont.load_default()


def capture_screenshot(driver) -> bytes:
    """Return the current viewport as PNG bytes."""
    return driver.get_screenshot_as_png()


def annotate_som(
    png_bytes: bytes,
    elements: list[PageElement],
    scroll_y: int = 0,
) -> bytes:
    """Overlay numbered bounding boxes (Set-of-Mark) on the screenshot.

    The DOM extractor returns viewport-relative bboxes, so we apply no
    scroll offset (the screenshot is the viewport).
    """
    img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    draw = ImageDraw.Draw(img, "RGBA")
    font = _load_font(13)

    drawn = 0
    for el in elements:
        if el.disabled:
            continue
        x, y, w, h = el.bbox
        # Only annotate elements roughly visible on this screenshot
        if y + h < 0 or y > img.height:
            continue
        color = _PALETTE[el.idx % len(_PALETTE)]

        # Translucent fill so dense pages stay readable
        draw.rectangle([(x, y), (x + w, y + h)], outline=color, width=2)

        # Number badge — anchored to the top-left corner
        label = str(el.idx)
        try:
            tw, th = draw.textsize(label, font=font)  # PIL <10
        except AttributeError:
            bbox = draw.textbbox((0, 0), label, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        bx0, by0 = max(0, x), max(0, y - th - 4)
        bx1, by1 = bx0 + tw + 6, by0 + th + 4
        draw.rectangle([(bx0, by0), (bx1, by1)], fill=color + (230,))
        draw.text((bx0 + 3, by0 + 1), label, fill=(255, 255, 255), font=font)
        drawn += 1

    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()


def downsample(png_bytes: bytes, max_width: int = 1280) -> bytes:
    """Downscale the image so the long edge fits in `max_width` pixels."""
    img = Image.open(io.BytesIO(png_bytes))
    if img.width <= max_width and img.height <= max_width:
        return png_bytes
    if img.width >= img.height:
        ratio = max_width / img.width
    else:
        ratio = max_width / img.height
    new_size = (max(1, int(img.width * ratio)), max(1, int(img.height * ratio)))
    img = img.resize(new_size, Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()


def save_to_disk(png_bytes: bytes, directory: Path, filename: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / filename
    path.write_bytes(png_bytes)
    return path


def b64(png_bytes: bytes) -> str:
    return base64.b64encode(png_bytes).decode("ascii")


def build_step_image(
    driver,
    observation: PageObservation,
    out_dir: Path,
    step_no: int,
    suffix: str = "",
) -> tuple[bytes, Path]:
    """Capture, annotate, save, and return (annotated_bytes, saved_path).

    Returns the *annotated* downsampled PNG for the LLM, and the path to
    the saved on-disk copy (also annotated, full-res).
    """
    raw_png = capture_screenshot(driver)
    annotated = annotate_som(raw_png, observation.elements, observation.scroll_y)
    suffix_part = f"_{suffix}" if suffix else ""
    fname = f"step_{step_no:03d}{suffix_part}.png"
    saved = save_to_disk(annotated, out_dir, fname)

    # Send a downsampled copy to the model to keep token spend bounded
    return downsample(annotated, max_width=1280), saved
