"""Detect the 8-column grid boundaries on a full-page schematic render.

The header band (between the two top horizontal frame rules) contains the
column numbers 1..8 separated by short vertical tick marks. We look for
dark clusters in that band: the 17 clusters alternate tick, digit, tick,
digit, ..., tick (9 ticks + 8 digits). Tick x-positions are the column
boundaries.

Usage:
    python3 -m trace.detect_column_grid \
        --full-png /path/to/<section>_sheet_<name>_full.png \
        --out      /path/to/pipeline_500dpi/<section>_sheet_<name>_grid.json \
        [--frame-left 337 --frame-right 5520]

If a full-page render isn't on disk, pass --pdf/--page to render it:
    python3 -m trace.detect_column_grid \
        --pdf  /path/to/10.pdf --page 0 \
        --out  /path/to/pipeline_500dpi/10_sheet_101_grid.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
from PIL import Image


N_COLS = 8


def detect(full_image_path: str, frame_left: int = 337, frame_right: int = 5520) -> dict:
    arr = np.array(Image.open(full_image_path).convert("L"))
    h, w = arr.shape

    row_dark = (arr[:500] < 128).sum(axis=1)
    full_rule = np.where(row_dark > w * 0.85)[0]
    if len(full_rule) < 2:
        raise RuntimeError("header band not found (no long horizontal rules)")
    top_rule_y = int(full_rule[0])
    next_rules = full_rule[full_rule > top_rule_y + 30]
    if not len(next_rules):
        raise RuntimeError("only one horizontal rule found near top")
    bot_rule_y = int(next_rules[0])

    band = arr[top_rule_y + 13: bot_rule_y - 4, :]
    col_dark = (band < 128).sum(axis=0)
    hits = np.where(col_dark > 3)[0]
    if not hits.size:
        raise RuntimeError("no dark content in header band")

    groups: list[tuple[int, int]] = []
    start = prev = int(hits[0])
    for x in hits[1:]:
        x = int(x)
        if x - prev > 20:
            groups.append((start, prev))
            start = x
        prev = x
    groups.append((start, prev))

    if len(groups) != 17:
        raise RuntimeError(
            f"expected 17 clusters (9 ticks + 8 digits), got {len(groups)}"
        )

    centers = [int((a + b) / 2) for a, b in groups]
    ticks_full = centers[0::2]
    digits_full = centers[1::2]
    cropped_bounds = [t - frame_left for t in ticks_full]
    cropped_bounds[0] = 0
    cropped_bounds[-1] = frame_right - frame_left

    return {
        "band_y_full": [top_rule_y, bot_rule_y],
        "ticks_full_x": ticks_full,
        "digits_full_x": digits_full,
        "cropped_boundaries_x": cropped_bounds,
        "cropped_centers_x": [d - frame_left for d in digits_full],
        "frame_x_full": [frame_left, frame_right],
    }


def _render_pdf_page(pdf: str, page: int, dpi: int = 500) -> str:
    import fitz
    doc = fitz.open(pdf)
    mat = fitz.Matrix(dpi / 72, dpi / 72)
    pix = doc[page].get_pixmap(matrix=mat, alpha=False)
    tmp = f"/tmp/detect_grid_{Path(pdf).stem}_{page}.png"
    pix.save(tmp)
    return tmp


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--full-png")
    ap.add_argument("--pdf")
    ap.add_argument("--page", type=int, default=0)
    ap.add_argument("--out", required=True)
    ap.add_argument("--frame-left", type=int, default=337)
    ap.add_argument("--frame-right", type=int, default=5520)
    args = ap.parse_args()

    if args.full_png:
        png = args.full_png
    elif args.pdf:
        png = _render_pdf_page(args.pdf, args.page)
    else:
        raise SystemExit("pass --full-png or --pdf")

    grid = detect(png, args.frame_left, args.frame_right)
    Path(args.out).write_text(json.dumps(grid, indent=2))
    bnds = grid["cropped_boundaries_x"]
    widths = [bnds[i + 1] - bnds[i] for i in range(N_COLS)]
    print(f"wrote {args.out}")
    print(f"  boundaries: {bnds}")
    print(f"  col widths: {widths}")


if __name__ == "__main__":
    main()
