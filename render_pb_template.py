#!/usr/bin/env python3
"""
Render PB (push button) templates as overlays on the schematic.

Anchors come from the OCR CSV via templates.py — every -PB* label found
on the sheet gets the same template offsets applied.
"""
import cv2
from pathlib import Path

from templates import (
    load_text_anchors, find_anchors_by_prefix,
    resolve_template, PB_TEMPLATE,
)


# Direction → small (dx, dy) for drawing arrows
_ARROW_VEC = {
    'up':    ( 0, -35),
    'down':  ( 0,  35),
    'left':  (-35,  0),
    'right': ( 35,  0),
}


def draw_template(vis, tpl):
    """Draw cyan box, anchor star, and green seed dots+arrows on `vis`."""
    cx, cy = tpl['anchor']
    x0, y0, x1, y1 = tpl['box']
    cv2.rectangle(vis, (x0, y0), (x1, y1), (255, 255, 0), 4)  # cyan
    cv2.drawMarker(vis, (cx, cy), (255, 255, 0), cv2.MARKER_STAR, 24, 3)
    cv2.putText(vis, tpl['label_text'], (cx - 60, cy - 45),
                cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 0), 2)
    for name, (sx, sy, sdir) in tpl['seeds'].items():
        cv2.circle(vis, (sx, sy), 12, (0, 255, 0), -1)
        cv2.circle(vis, (sx, sy), 14, (0, 0, 0), 2)
        adx, ady = _ARROW_VEC[sdir]
        cv2.arrowedLine(vis, (sx, sy), (sx + adx, sy + ady),
                        (0, 255, 0), 3, tipLength=0.4)
        cv2.putText(vis, f'{name} ({sdir})',
                    (sx + 18, sy - 8),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 2)


def main():
    img_path = 'extraction_results/10_sheet_101_500dpi.png'
    csv_path = 'extraction_results/10_sheet_101_text_500dpi.csv'

    img = cv2.imread(img_path)
    anchors = load_text_anchors(csv_path)
    pb_anchors = find_anchors_by_prefix(anchors, PB_TEMPLATE['label_prefix'])
    print(f'Found {len(pb_anchors)} PB labels:')
    for a in pb_anchors:
        print(f"  {a['text']}  sheet={a['sheet']}  center=({a['cx']},{a['cy']})")

    if not pb_anchors:
        return

    vis = img.copy()
    for a in pb_anchors:
        tpl = resolve_template(PB_TEMPLATE, a)
        print(f"\nTemplate for {a['text']} at {tpl['anchor']}:")
        print(f"  box  = {tpl['box']}")
        for name, (sx, sy, sdir) in tpl['seeds'].items():
            print(f"  seed {name}: ({sx},{sy}) dir={sdir}")
        draw_template(vis, tpl)

    full_path = 'extraction_results/pb_template.png'
    Path(full_path).parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(full_path, vis)

    # Tight crop around the first PB instance
    first = resolve_template(PB_TEMPLATE, pb_anchors[0])
    x0, y0, x1, y1 = first['box']
    crop = vis[max(0, y0 - 60):y1 + 60, max(0, x0 - 80):x1 + 80]
    crop_path = 'extraction_results/pb_template_crop.png'
    cv2.imwrite(crop_path, crop)

    finder_path = '/Users/josephgorenflo/Documents/traceagentmain/extraction_results_500dpi/pb_template_crop.png'
    Path(finder_path).parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(finder_path, crop)
    print(f'\nSaved:\n  {full_path}\n  {crop_path}\n  {finder_path}')


if __name__ == '__main__':
    main()
