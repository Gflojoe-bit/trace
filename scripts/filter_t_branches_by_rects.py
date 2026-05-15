#!/usr/bin/env python3
"""
Filter T-branch start seeds against rectangle boundaries.

Pass-2 traces seeded from T-branch starts can walk along the dashed
outlines of device rectangles (Grounding Pad on sheet 10/101 was the
trigger case).  This filter drops T-branches whose direction would
walk parallel to a rectangle edge they're sitting on — "boundary
walks".

It does NOT drop branches that head perpendicular into a rectangle's
interior — primary device traces (CB, MSP, CONT, ...) already cover
those wires, and pass-2's existing coverage check will skip duplicates.

Reads:
    extraction/<sheet_id>/t_branches.json
    extraction/<sheet_id>/<sheet_id>_rectangles.json
        (each rect is {bbox: [x_min, y_min, x_max, y_max],
                       accepted: bool, ...})
        Only `accepted: true` rectangles are considered as boundary
        sources.  Override the rectangles JSON path with --rects.

Writes:
    extraction/<sheet_id>/t_branches_filtered.json   (kept)
    extraction/<sheet_id>/t_branches_rejected.json   (rejected w/ reason)

Usage:
    python3 scripts/filter_t_branches_by_rects.py 10_sheet_101
    python3 scripts/filter_t_branches_by_rects.py 10_sheet_101 \
        --rects /path/to/custom_rects.json
    python3 scripts/filter_t_branches_by_rects.py 11_sheet_15 --margin 8
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


EXTRACTION = Path('/Users/josephgorenflo/Documents/traceagentmain/extraction')

# How many px counts as "on" a rectangle edge.  Tight, since rect
# outlines are 3-px thick and our trace positions are snapped to wire
# centers.
DEFAULT_MARGIN = 5


def boundary_walk_reason(bx: int, by: int, bdir: str,
                          rect: dict, margin: int) -> str | None:
    """If (bx, by) sits on an edge of `rect` AND bdir is parallel
    to that edge, return a reason string.  Otherwise None.

    "Parallel to top/bottom edge" = left or right direction.
    "Parallel to left/right edge" = up or down direction.
    """
    bbox = rect.get('bbox')
    if not bbox or len(bbox) != 4:
        return None
    x0, y0, x1, y1 = bbox

    near_top   = abs(by - y0) <= margin and x0 - margin <= bx <= x1 + margin
    near_bot   = abs(by - y1) <= margin and x0 - margin <= bx <= x1 + margin
    near_left  = abs(bx - x0) <= margin and y0 - margin <= by <= y1 + margin
    near_right = abs(bx - x1) <= margin and y0 - margin <= by <= y1 + margin

    if (near_top or near_bot) and bdir in ('left', 'right'):
        edge = 'top' if near_top else 'bot'
        return f'boundary_walk_{edge}_{bdir}_rect[{x0},{y0},{x1},{y1}]'
    if (near_left or near_right) and bdir in ('up', 'down'):
        edge = 'left' if near_left else 'right'
        return f'boundary_walk_{edge}_{bdir}_rect[{x0},{y0},{x1},{y1}]'
    return None


def filter_branches(t_branches: list[dict], rectangles: list[dict],
                    margin: int) -> tuple[list[dict], list[dict]]:
    accepted_rects = [r for r in rectangles if r.get('accepted', True)]
    kept: list[dict] = []
    rejected: list[dict] = []
    for b in t_branches:
        bx, by, bdir = b.get('x'), b.get('y'), b.get('dir')
        if bx is None or by is None or bdir is None:
            rejected.append({**b, 'reject_reason': 'missing_fields'})
            continue
        reason = None
        for rect in accepted_rects:
            reason = boundary_walk_reason(bx, by, bdir, rect, margin)
            if reason:
                break
        if reason:
            rejected.append({**b, 'reject_reason': reason})
        else:
            kept.append(b)
    return kept, rejected


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('sheet_id', help='e.g. 10_sheet_101')
    ap.add_argument('--branches', type=Path,
                    help='override t_branches.json path')
    ap.add_argument('--rects', type=Path,
                    help='override <sheet>_rectangles.json path')
    ap.add_argument('--margin', type=int, default=DEFAULT_MARGIN,
                    help=f'px tolerance for "on an edge" (default {DEFAULT_MARGIN})')
    args = ap.parse_args(argv)

    sheet_dir = EXTRACTION / args.sheet_id
    branches_path = args.branches or (sheet_dir / 't_branches.json')
    rects_path = args.rects or (sheet_dir / f'{args.sheet_id}_rectangles.json')

    for p in (branches_path, rects_path):
        if not p.exists():
            print(f'ERR: missing {p}', file=sys.stderr)
            return 2

    branches_doc = json.loads(branches_path.read_text())
    rects_doc = json.loads(rects_path.read_text())

    t_branches = branches_doc.get('t_branches', [])
    rectangles = rects_doc.get('rectangles', [])

    kept, rejected = filter_branches(t_branches, rectangles, args.margin)

    kept_path = sheet_dir / 't_branches_filtered.json'
    rejected_path = sheet_dir / 't_branches_rejected.json'

    kept_path.write_text(json.dumps({
        'sheet_id': args.sheet_id,
        'margin': args.margin,
        'count': len(kept),
        't_branches': kept,
    }, indent=2))
    rejected_path.write_text(json.dumps({
        'sheet_id': args.sheet_id,
        'margin': args.margin,
        'count': len(rejected),
        't_branches': rejected,
    }, indent=2))

    n_in = len(t_branches)
    n_kept = len(kept)
    n_rej = len(rejected)
    n_rects = sum(1 for r in rectangles if r.get('accepted', True))
    print(f'{args.sheet_id}: {n_in} input, {n_kept} kept, {n_rej} rejected '
          f'(margin={args.margin}, {n_rects} accepted rects)')
    print(f'  → {kept_path}')
    print(f'  → {rejected_path}')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
