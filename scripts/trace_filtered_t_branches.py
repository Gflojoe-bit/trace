#!/usr/bin/env python3
"""
Run trace_slope from every T-branch seed in t_branches_filtered.json
and append the resulting segments to extraction/<sheet>/segments.json.

Pipeline position:
    trace_all_templates.py  (primary traces + dot-based pass-2)
        → detect_rectangles_scan.py  (rectangle finder)
            → scripts/dump_t_branches.py
                → scripts/filter_t_branches_by_rects.py
                    → THIS SCRIPT (pass-3: rect-aware T-branch seeds)
                        → mapper.py  (re-run to pick up new segments)

Each seed in t_branches_filtered.json becomes one pass-3 trace
labelled `P3_branch_<x>_<y>_<dir>`.  Coverage / lasso safety / wire-
extent checks happen INSIDE trace_slope per-step; we just spawn the
trace and append the result.

Reads:
    pipeline_500dpi/<sheet_id>.png             — original image
    extraction/<sheet_id>/segments.json        — existing trace output
    extraction/<sheet_id>/t_branches_filtered.json  — pass-3 seed list

Writes:
    extraction/<sheet_id>/segments.json        — appended in place
    extraction/<sheet_id>/segments_t_branches.json  — only the new
                                                       pass-3 segments
                                                       (for inspection)

Usage:
    python3 scripts/trace_filtered_t_branches.py 10_sheet_101
    python3 scripts/trace_filtered_t_branches.py 11_sheet_15 \
        --image-dir /some/where  --skip-empty
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import cv2
import numpy as np


REPO = Path(__file__).resolve().parent.parent
TRACE_PKG = REPO / 'trace'
sys.path.insert(0, str(TRACE_PKG))

from crosshair_tracer import Crosshair, find_center, ORIENT  # noqa: E402
from trace_all_templates import trace_one, result_to_segment, draw_result  # noqa: E402


MAIN_REPO = Path('/Users/josephgorenflo/Documents/traceagentmain')
EXTRACTION = MAIN_REPO / 'extraction'
DEFAULT_IMAGE_DIR = (MAIN_REPO / '.claude' / 'worktrees'
                     / 'pipeline-generalize' / 'pipeline_500dpi')


def load_binary(image_path: Path) -> np.ndarray:
    img = cv2.imread(str(image_path))
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    _, binary = cv2.threshold(gray, 140, 255, cv2.THRESH_BINARY_INV)
    return binary


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('sheet_id', help='e.g. 10_sheet_101')
    ap.add_argument('--image-dir', type=Path, default=DEFAULT_IMAGE_DIR,
                    help='where to find <sheet_id>.png')
    ap.add_argument('--skip-empty', action='store_true',
                    help='do nothing (silently) when no filtered seeds')
    args = ap.parse_args(argv)

    sheet_dir = EXTRACTION / args.sheet_id
    filtered_path = sheet_dir / 't_branches_filtered.json'
    segments_path = sheet_dir / 'segments.json'
    image_path = args.image_dir / f'{args.sheet_id}.png'

    for p in (filtered_path, segments_path, image_path):
        if not p.exists():
            print(f'ERR: missing {p}', file=sys.stderr)
            return 2

    filtered = json.loads(filtered_path.read_text()).get('t_branches', [])
    if not filtered:
        msg = f'{args.sheet_id}: no filtered T-branch seeds'
        if not args.skip_empty:
            print(msg)
        return 0

    binary = load_binary(image_path)
    ch = Crosshair()
    H, W = binary.shape

    new_results = []
    for b in filtered:
        bx, by, bdir = b.get('x'), b.get('y'), b.get('dir')
        if bx is None or by is None or bdir is None:
            continue
        if not (0 <= bx < W and 0 <= by < H):
            continue
        label = f'P3_branch_{bx}_{by}_{bdir}'
        # Seed at the branch position; trace_one will find_center.
        # No mute zones (mute is for primary CB/MSP-style traces only).
        r = trace_one(binary, ch, bx, by, bdir, label,
                      mute_zones=None)
        # Sanity: skip results that didn't actually walk.
        path_pts = sum(len(sp) for sp in r.get('paths', []))
        if path_pts < 2:
            continue
        new_results.append(r)

    # Convert to segment dicts and append.
    new_segments = [result_to_segment(r, 'P3_BRANCH') for r in new_results]

    data = json.loads(segments_path.read_text())
    existing = data.get('segments', [])
    data['segments'] = existing + new_segments
    segments_path.write_text(json.dumps(data, indent=2))

    only_new = {'sheet_id': args.sheet_id,
                'count': len(new_segments),
                'segments': new_segments}
    (sheet_dir / 'segments_t_branches.json').write_text(
        json.dumps(only_new, indent=2))

    # Overlay pass-3 traces on the existing all_templates_trace.png
    # so they're visible in the trace packet.  Distinct color (yellow
    # BGR=(0,255,255), thickness 3) plus a star marker at each seed
    # start.
    overlay_path = sheet_dir / 'all_templates_trace.png'
    if overlay_path.exists() and new_results:
        vis = cv2.imread(str(overlay_path))
        if vis is not None:
            P3_COLOR = (0, 255, 255)  # yellow BGR
            for r in new_results:
                draw_result(vis, r, P3_COLOR, 3)
                if r.get('paths') and r['paths'][0]:
                    sx, sy = r['paths'][0][0]
                    cv2.drawMarker(vis, (int(sx), int(sy)),
                                   P3_COLOR, cv2.MARKER_DIAMOND, 16, 2)
            cv2.imwrite(str(overlay_path), vis)
            print(f'  → {overlay_path}  (pass-3 overlaid in yellow)')

    print(f'{args.sheet_id}: {len(filtered)} filtered seeds → '
          f'{len(new_results)} pass-3 traces appended')
    print(f'  → {segments_path}  (now {len(data["segments"])} segments total)')
    print(f'  → {sheet_dir / "segments_t_branches.json"}  '
          f'(only the {len(new_segments)} pass-3 entries)')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
