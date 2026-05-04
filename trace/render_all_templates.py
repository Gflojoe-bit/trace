#!/usr/bin/env python3
"""
Render every template's box + seed dots on the schematic — no tracing.

For visual auditing of where our CB/PB/XREF templates place themselves
after OCR-anchor resolution. CB gets cyan box, PB gets magenta, XREF
gets lime green. Anchor stars are yellow. Seed dots are colored by
direction.
"""
import cv2
from pathlib import Path

from templates import (
    load_text_anchors, get_all_resolved_templates,
)
from crosshair_tracer import Crosshair


KIND_COLORS = {
    'CB':            (255, 255,   0),   # cyan
    'PB':            (255,   0, 255),   # magenta
    'XREF':          (100, 255, 100),   # lime green
    'TERM':          (  0, 165, 255),   # orange
    'PE':            (  0,  80, 180),   # dark orange/brown
    'PE_BUSBAR':     (  0, 180, 255),   # light orange
    'PE_WIRE_LABEL': ( 50, 200, 255),   # gold/amber
    'CT':            (200, 100, 255),   # pink/violet
}

DIR_VEC = {
    'up':    ( 0, -28),
    'down':  ( 0,  28),
    'left':  (-28,  0),
    'right': ( 28,  0),
}


def draw_one(vis, kind, tpl):
    color = KIND_COLORS.get(kind, (200, 200, 200))
    cx, cy = tpl['anchor']
    x0, y0, x1, y1 = tpl['box']
    cv2.rectangle(vis, (x0, y0), (x1, y1), color, 3)
    cv2.drawMarker(vis, (cx, cy), (0, 255, 255), cv2.MARKER_STAR, 18, 2)
    # Small text label on CB/PB so the user knows which template box is which.
    if kind in ('CB', 'PB'):
        cv2.putText(vis, tpl.get('label_text', kind),
                    (x0 - 2, y0 - 6),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2)
    # Mark the detected dot center (if the resolver found one)
    dot_center = tpl.get('dot_center')
    if dot_center:
        cv2.circle(vis, dot_center, 4, (0, 0, 255), -1)    # red dot
        cv2.circle(vis, dot_center, 7, (255, 255, 255), 1)
    for name, (sx, sy, sdir) in tpl['seeds'].items():
        H, W = vis.shape[:2]
        if not (0 <= sx < W and 0 <= sy < H):
            continue   # off-image seed, skip
        cv2.circle(vis, (sx, sy), 9, (0, 220, 0), -1)
        cv2.circle(vis, (sx, sy), 11, (0, 0, 0), 2)
        adx, ady = DIR_VEC[sdir]
        cv2.arrowedLine(vis, (sx, sy), (sx + adx, sy + ady),
                        (0, 220, 0), 2, tipLength=0.4)


def main():
    img_path = 'pipeline_500dpi/10_sheet_101.png'
    csv_path = 'pipeline_500dpi/10_sheet_101_paragraphs.csv'
    out_path = 'pipeline_500dpi/all_templates_overlay.png'

    img = cv2.imread(img_path)
    if img is None:
        print(f'cannot load {img_path}')
        return
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    _, binary = cv2.threshold(gray, 140, 255, cv2.THRESH_BINARY_INV)
    ch = Crosshair()

    anchors = load_text_anchors(csv_path)
    resolved = get_all_resolved_templates(anchors, binary=binary, ch=ch)

    print(f'Rendering {len(resolved)} template instances:')
    by_kind = {}
    for kind, tpl in resolved:
        by_kind[kind] = by_kind.get(kind, 0) + 1
    for k, n in by_kind.items():
        print(f'  {k}: {n}')

    vis = img.copy()
    for kind, tpl in resolved:
        draw_one(vis, kind, tpl)

    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(out_path, vis)
    print(f'\nSaved: {out_path}')


if __name__ == '__main__':
    main()
