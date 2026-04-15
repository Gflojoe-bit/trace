#!/usr/bin/env python3
"""
Run every seed from every template (CB + PB) and draw them all on one image.

Used to see how the tracer behaves on a full sheet before we add support
for dashed-line traces. PB seeds will currently dead-end at the dashed
ground wire — that's expected and what we want to see.
"""
import cv2
import argparse
from pathlib import Path

from crosshair_tracer import Crosshair, find_center, ORIENT, DOT_RADIUS
from trace_from_seed import trace_slope
from templates import (
    load_text_anchors, find_anchors, find_anchors_by_prefix,
    resolve_template, CB_TEMPLATE, PB_TEMPLATE,
)


# Distinct colors per seed group
CB_COLORS = {
    'L1': (255, 100,   0),  # blue
    'L2': (  0, 255,   0),  # green
    'L3': (  0,   0, 255),  # red
}
PB_COLORS = {
    'top':    (255,   0, 255),  # magenta
    'right':  (255, 200,   0),  # orange-cyan
    'bottom': (  0, 200, 255),  # yellow
}
BRANCH_COLOR = (0, 255, 255)


def trace_one(binary, ch, sx, sy, sdir, label):
    cx, cy = find_center(binary, sx, sy, ORIENT[sdir])
    paths, events, branches = trace_slope(binary, cx, cy, sdir, ch, label)
    return {
        'label': label,
        'seed':  (cx, cy),
        'dir':   sdir,
        'paths': paths,
        'events': events,
        'branches': branches,
    }


def draw_result(vis, r, color, thickness):
    for seg in r['paths']:
        for j in range(len(seg) - 1):
            cv2.line(vis, seg[j], seg[j + 1], color, thickness)
    if r['paths']:
        cv2.drawMarker(vis, r['paths'][0][0], (0, 255, 255),
                       cv2.MARKER_STAR, 18, 3)
    for ev in r['events']:
        if 'x' not in ev or 'y' not in ev:
            continue
        pos = (ev['x'], ev['y'])
        t = ev['type']
        if t == 'dot':
            cv2.circle(vis, pos, DOT_RADIUS, (0, 0, 255), 2)
        elif t == 'corner':
            cv2.circle(vis, pos, 8, (0, 165, 255), -1)
        elif t == 'T_terminate':
            cv2.drawMarker(vis, pos, (0, 0, 255),
                           cv2.MARKER_DIAMOND, 20, 3)
        elif t == 'stub_end':
            cv2.drawMarker(vis, pos, (0, 0, 255),
                           cv2.MARKER_SQUARE, 20, 3)
        elif t == 'blade':
            cv2.drawMarker(vis, pos, (255, 0, 255),
                           cv2.MARKER_STAR, 30, 4)
            cv2.putText(vis, 'BLADE', (pos[0] + 18, pos[1] + 5),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 0, 255), 2)
        elif t == 'label':
            cv2.circle(vis, pos, 10, (0, 255, 255), 2)
        elif t == 'dead_end':
            cv2.drawMarker(vis, pos, (0, 0, 255),
                           cv2.MARKER_CROSS, 18, 3)
        elif t == 'fuse_enter':
            cv2.drawMarker(vis, pos, (255, 100, 255),
                           cv2.MARKER_TRIANGLE_DOWN, 14, 2)
        elif t == 'fuse_exit':
            cv2.drawMarker(vis, pos, (255, 100, 255),
                           cv2.MARKER_TRIANGLE_UP, 14, 2)
    for b in r['branches']:
        cv2.circle(vis, (b['x'], b['y']), 6, BRANCH_COLOR, -1)


def print_summary(group, results):
    print(f"\n=== {group} ===")
    fmt = (f"{'seed':>14s}  {'segs':>4s}  {'dots':>4s}  {'lbls':>4s}  "
           f"{'corn':>4s}  {'br':>3s}  {'fuse':>4s}  {'blades':>6s}  {'stop':>12s}")
    print(fmt)
    print('-' * 80)
    for r in results:
        events = r['events']
        dots = len([e for e in events if e['type'] == 'dot'])
        lbls = len([e for e in events if e['type'] == 'label'])
        corn = len([e for e in events if e['type'] == 'corner'])
        fuse = len([e for e in events if e['type'] == 'fuse_enter'])
        blades = len([e for e in events if e['type'] == 'blade'])
        br = len(r['branches'])
        stop = events[-1]['type'] if events else 'max'
        print(f"{r['label']:>14s}  {len(r['paths']):>4d}  {dots:>4d}  "
              f"{lbls:>4d}  {corn:>4d}  {br:>3d}  {fuse:>4d}  "
              f"{blades:>6d}  {stop:>12s}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--image', default='extraction_results/10_sheet_101_500dpi.png')
    ap.add_argument('--csv',   default='extraction_results/10_sheet_101_text_500dpi.csv')
    ap.add_argument('--output', default='extraction_results/all_templates_trace.png')
    args = ap.parse_args()

    img = cv2.imread(args.image)
    if img is None:
        print(f'cannot load {args.image}')
        return
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    _, binary = cv2.threshold(gray, 140, 255, cv2.THRESH_BINARY_INV)
    ch = Crosshair()

    anchors = load_text_anchors(args.csv)
    print(f'Image: {img.shape[1]}x{img.shape[0]}')

    # === CB trace ===
    cb_results = []
    for cb_anchor in find_anchors(anchors, CB_TEMPLATE['label_text']):
        tpl = resolve_template(CB_TEMPLATE, cb_anchor)
        for name, (sx, sy, sdir) in tpl['seeds'].items():
            cb_results.append(trace_one(binary, ch, sx, sy, sdir, name))

    # === PB trace ===
    pb_results = []
    for pb_anchor in find_anchors_by_prefix(anchors, PB_TEMPLATE['label_prefix']):
        pb_id = pb_anchor['text'].lstrip('-')
        tpl = resolve_template(PB_TEMPLATE, pb_anchor)
        for name, (sx, sy, sdir) in tpl['seeds'].items():
            pb_results.append(trace_one(binary, ch, sx, sy, sdir, f'{pb_id}_{name}'))

    print_summary('CB template', cb_results)
    print_summary('PB template', pb_results)

    # === Render combined visualization ===
    vis = img.copy()
    for r in cb_results:
        wire = r['label'].split('_')[0]      # L1, L2, L3
        side = r['label'].split('_')[1]      # top, bot
        color = CB_COLORS.get(wire, (200, 200, 200))
        thickness = 4 if side == 'top' else 2
        draw_result(vis, r, color, thickness)
    for r in pb_results:
        kind = r['label'].split('_')[-1]     # top, right, bottom
        color = PB_COLORS.get(kind, (200, 200, 200))
        draw_result(vis, r, color, 4)

    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(args.output, vis)
    finder = '/Users/josephgorenflo/Documents/traceagentmain/extraction_results_500dpi/all_templates_trace.png'
    Path(finder).parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(finder, vis)
    print(f'\nSaved:\n  {args.output}\n  {finder}')


if __name__ == '__main__':
    main()
