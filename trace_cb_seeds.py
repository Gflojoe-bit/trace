#!/usr/bin/env python3
"""
Trace all 6 CB wire seeds and draw them together.

Uses trace_slope() and the seed template from trace_from_seed.py.
Produces a single visualization showing all 6 traces color-coded by wire:
  L1 = Blue  (top seed thick, bottom seed thin)
  L2 = Green (top seed thick, bottom seed thin)
  L3 = Red   (top seed thick, bottom seed thin)

Usage:
    python3 trace_cb_seeds.py
    python3 trace_cb_seeds.py --image extraction_results/10_sheet_101_500dpi.png
"""
import cv2
import argparse
import json
from pathlib import Path

from crosshair_tracer import Crosshair, find_center, ORIENT, DOT_RADIUS
from trace_from_seed import trace_slope, draw_trace, resolve_seeds_for_image
from templates import CB_TEMPLATE


# Color per wire (L1/L2/L3)
WIRE_COLORS = {
    'L1': (255, 100, 0),    # Blue
    'L2': (0, 255, 0),       # Green
    'L3': (0, 0, 255),       # Red
}
BRANCH_COLOR = (0, 255, 255)  # Yellow


def run_all_seeds(binary, ch, H, W, image_path):
    """Run trace_slope on all 6 CB seeds. Returns list of per-seed results."""
    all_seeds = resolve_seeds_for_image(image_path)
    cb_seed_names = list(CB_TEMPLATE['seeds'].keys())   # L1_top, L1_bot, ...
    results = []
    for name in cb_seed_names:
        if name not in all_seeds:
            continue
        sx, sy, sdir = all_seeds[name]
        cx, cy = find_center(binary, sx, sy, ORIENT[sdir])
        paths, events, branches = trace_slope(binary, cx, cy, sdir, ch, name)
        results.append({
            'name': name,
            'seed': (cx, cy),
            'dir': sdir,
            'paths': paths,
            'events': events,
            'branches': branches,
        })
    return results


def draw_all_traces(img, results):
    """Draw all 6 traces onto one image."""
    vis = img.copy()

    for r in results:
        name = r['name']
        wire = name.split('_')[0]  # L1, L2, L3
        side = name.split('_')[1]  # top, bot
        color = WIRE_COLORS[wire]
        thickness = 4 if side == 'top' else 2

        for seg in r['paths']:
            for j in range(len(seg) - 1):
                cv2.line(vis, seg[j], seg[j + 1], color, thickness)

        # Start marker
        if r['paths']:
            cv2.drawMarker(vis, r['paths'][0][0], (0, 255, 255),
                           cv2.MARKER_STAR, 18, 3)

        # Event markers
        for ev in r['events']:
            if 'x' not in ev or 'y' not in ev:
                continue
            t = ev['type']
            pos = (ev['x'], ev['y'])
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
                               cv2.MARKER_CROSS, 15, 3)
            elif t == 'diagonal':
                cv2.drawMarker(vis, pos, (0, 0, 255),
                               cv2.MARKER_TILTED_CROSS, 20, 3)

        # Branch seeds (dots)
        for b in r['branches']:
            cv2.circle(vis, (b['x'], b['y']), 6, BRANCH_COLOR, -1)

    return vis


def print_summary(results):
    """Print a summary table of all traces."""
    print(f'{"Seed":>8s}  {"Segs":>4s}  {"Dots":>4s}  {"Labels":>6s}  '
          f'{"Corners":>7s}  {"Branches":>8s}  {"Blades":>6s}  {"Stop":>12s}')
    print('-' * 75)
    for r in results:
        events = r['events']
        dots = len([e for e in events if e['type'] == 'dot'])
        labels = len([e for e in events if e['type'] == 'label'])
        corners = len([e for e in events if e['type'] == 'corner'])
        blades = len([e for e in events if e['type'] == 'blade'])
        brs = len(r['branches'])
        stop = events[-1]['type'] if events else 'max'
        print(f'{r["name"]:>8s}  {len(r["paths"]):>4d}  {dots:>4d}  '
              f'{labels:>6d}  {corners:>7d}  {brs:>8d}  {blades:>6d}  {stop:>12s}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--image', default='extraction_results/10_sheet_101_500dpi.png')
    ap.add_argument('--output', default='extraction_results/cb_all_seeds.png')
    ap.add_argument('--json', default='extraction_results/cb_all_seeds.json')
    args = ap.parse_args()

    img = cv2.imread(args.image)
    if img is None:
        print(f'Cannot load {args.image}')
        return

    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    _, binary = cv2.threshold(gray, 140, 255, cv2.THRESH_BINARY_INV)
    H, W = gray.shape
    ch = Crosshair()

    print(f'Image: {W}x{H}')
    cb_count = len(CB_TEMPLATE['seeds'])
    print(f'Running {cb_count} seeds...\n')

    results = run_all_seeds(binary, ch, H, W, args.image)

    print_summary(results)
    print()

    # Print events per seed
    for r in results:
        print(f'--- {r["name"]} ---')
        for i, seg in enumerate(r['paths']):
            print(f'  S{i+1}: {seg[0]} -> {seg[-1]}  ({len(seg)} pts)')
        for ev in r['events']:
            print(f'  {ev}')
        print()

    # Draw combined visualization
    vis = draw_all_traces(img, results)

    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(args.output, vis)

    finder_path = f'/Users/josephgorenflo/Documents/traceagentmain/extraction_results_500dpi/cb_all_seeds.png'
    Path(finder_path).parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(finder_path, vis)

    # Save JSON summary (no path points, just events/branches/segment metadata)
    json_data = []
    for r in results:
        json_data.append({
            'name': r['name'],
            'seed': list(r['seed']),
            'dir': r['dir'],
            'segments': [
                {'start': list(seg[0]), 'end': list(seg[-1]), 'points': len(seg)}
                for seg in r['paths']
            ],
            'events': r['events'],
            'branches': [
                {'x': b['x'], 'y': b['y'], 'dir': b['dir'], 'label': b['label']}
                for b in r['branches']
            ],
        })
    Path(args.json).parent.mkdir(parents=True, exist_ok=True)
    with open(args.json, 'w') as f:
        json.dump(json_data, f, indent=2)

    print(f'Saved:')
    print(f'  {args.output}')
    print(f'  {finder_path}')
    print(f'  {args.json}')


if __name__ == '__main__':
    main()
