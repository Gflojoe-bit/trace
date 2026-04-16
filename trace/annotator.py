"""
Annotator — draws every filtered text box onto the schematic render.
Color-codes by tag classification so components, locations, cross-refs,
wires, and descriptive text stand apart visually.
"""

import re
from pathlib import Path
from typing import Dict, List, Optional

from PIL import Image, ImageDraw, ImageFont


COMPONENT_RE = re.compile(r"-[A-Z]+\d+")
LOCATION_RE = re.compile(r"\+[A-Z0-9]+")
CROSS_REF_RE = re.compile(r"=\d+[/-][\w.]+")
WIRE_RE = re.compile(r"-W\d+")

COLOR_BY_TAG = {
    "component":           (220, 30, 30),
    "location":            (30, 80, 220),
    "cross_ref":           (30, 170, 30),
    "wire":                (230, 130, 0),
    "component+location":  (160, 40, 180),
    "component+wire":      (180, 100, 40),
    "wire+location":       (180, 100, 40),
    "component+cross_ref": (80, 120, 180),
    "component+location+cross_ref": (130, 60, 150),
    "text":                (120, 120, 120),
    "other":               (180, 180, 180),
}


def classify(text: str) -> str:
    """Return a '+'-joined tag like 'component+location' for a paragraph."""
    if text.startswith("*"):
        text = text[1:]
    tags = []
    if COMPONENT_RE.search(text):
        tags.append("component")
    if LOCATION_RE.search(text):
        tags.append("location")
    if CROSS_REF_RE.search(text):
        tags.append("cross_ref")
    if WIRE_RE.search(text):
        tags.append("wire")
    if not tags:
        tags.append("text" if any(c.isalpha() for c in text) else "other")
    return "+".join(tags)


def pick_color(tag: str):
    if tag in COLOR_BY_TAG:
        return COLOR_BY_TAG[tag]
    return COLOR_BY_TAG.get(tag.split("+")[0], (90, 90, 90))


def _load_font(size: int = 22):
    candidates = [
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            pass
    return ImageFont.load_default()


def annotate(image_path: str,
             paragraphs: List[Dict],
             output_path: str,
             font_size: int = 22,
             draw_legend: bool = True) -> str:
    """Draw every paragraph bbox onto `image_path` and save to `output_path`.

    Paragraphs are from `paragraph_filter.apply_filter()` output. Each
    must have `text_nospace`, `x`, `y`, `width`, `height`, and optionally
    `rule` (truthy => split, thicker stroke).
    """
    img = Image.open(image_path).convert("RGB")
    draw = ImageDraw.Draw(img)
    font = _load_font(font_size)

    tag_counts: Dict[str, int] = {}

    for p in paragraphs:
        text = p.get("text_nospace") or p.get("text", "")
        tag = classify(text)
        tag_counts[tag] = tag_counts.get(tag, 0) + 1
        color = pick_color(tag)

        x1, y1 = p["x"], p["y"]
        x2, y2 = x1 + p["width"], y1 + p["height"]
        stroke = 3 if p.get("rule") else 2
        draw.rectangle((x1, y1, x2, y2), outline=color, width=stroke)
        draw.text((x1 + 2, y1 + 2), text[:32], fill=color, font=font)

    if draw_legend:
        legend_x, legend_y = 20, 20
        legend_tags = [(t, c) for t, c in COLOR_BY_TAG.items()
                       if tag_counts.get(t, 0) > 0]
        draw.rectangle(
            (legend_x - 10, legend_y - 10,
             legend_x + 540, legend_y + 30 * len(legend_tags) + 40),
            fill=(255, 255, 255), outline=(0, 0, 0), width=2,
        )
        for i, (tag, color) in enumerate(legend_tags):
            yy = legend_y + i * 30
            draw.rectangle((legend_x, yy, legend_x + 24, yy + 20),
                           fill=color, outline=color)
            count = tag_counts.get(tag, 0)
            draw.text((legend_x + 34, yy - 2),
                      f"{tag:<32} {count}", fill=(0, 0, 0), font=font)
        yy = legend_y + len(legend_tags) * 30 + 4
        split_count = sum(1 for p in paragraphs if p.get("rule"))
        draw.text((legend_x, yy),
                  f"total boxes: {len(paragraphs)}  "
                  f"(thick={split_count} from splits)",
                  fill=(0, 0, 0), font=font)

    img.save(output_path, "PNG")
    return output_path
