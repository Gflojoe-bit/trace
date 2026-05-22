#!/usr/bin/env python3
"""
List every T-branch start the tracer found on a given sheet.

A "T-branch start" is the position where a perpendicular wire branches
off a primary trace's main path.  These are exactly the seed points
that pass-2 needs to consider to discover wires the primary trace
recorded but didn't follow.

For each branch this prints:
    seed_id (the primary trace that recorded it)
    branch x, y          (position on the perpendicular wire's center)
    dir                  (which way the branch heads off)
    step                 (which step in the primary trace recorded it)
    n_branches_at_step   (1 = single-branch T-junction, 2+ = crossing)
    discarded_at_step    (count of stub probes that rejected here too)

Usage:
    python3 scripts/list_t_branch_starts.py 10_sheet_101
    python3 scripts/list_t_branch_starts.py 11_sheet_15 --singles-only
    python3 scripts/list_t_branch_starts.py 10_sheet_101 --near 981 1500

The 'singles-only' filter is what pass-2 wants — those are T-branch
starts where exactly one perpendicular took off (a real T, not a 4-way
crossing where other primary seeds likely already cover the
perpendiculars).
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path


EXTRACTION = Path('/Users/josephgorenflo/Documents/traceagentmain/extraction')


def load_segments(sheet_id: str) -> dict:
    path = EXTRACTION / sheet_id / 'segments.json'
    if not path.exists():
        print(f'ERR: no segments.json at {path}', file=sys.stderr)
        sys.exit(2)
    return json.loads(path.read_text())


def t_branch_starts(seg: dict) -> list[dict]:
    """Walk one primary trace's events + branches and emit a record
    per recorded branch.  Returns a list ordered by step."""
    sid = seg.get('seed_id', '?')
    events = seg.get('events', [])
    branches = seg.get('branches', [])

    branch_events = [ev for ev in events if ev.get('type') == 'branch']
    discarded_events = [ev for ev in events if ev.get('type') == 'branch_discarded']

    # Count real branches per step (single = T, multi = crossing)
    step_branch_count = Counter(ev['step'] for ev in branch_events)
    step_discard_count = Counter(ev['step'] for ev in discarded_events)

    # branches and branch_events are lockstep — i-th branch dict has
    # the same step as the i-th 'branch' event.
    out = []
    for i, b in enumerate(branches):
        if i >= len(branch_events):
            break  # safety: shouldn't happen
        step = branch_events[i]['step']
        out.append({
            'seed_id': sid,
            'x': b.get('x'),
            'y': b.get('y'),
            'dir': b.get('dir'),
            'step': step,
            'n_branches_at_step': step_branch_count[step],
            'n_discarded_at_step': step_discard_count.get(step, 0),
            'is_single_branch': step_branch_count[step] == 1,
        })
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('sheet_id', help='e.g. 10_sheet_101')
    ap.add_argument('--singles-only', action='store_true',
                    help='only T-junctions where exactly one branch took off')
    ap.add_argument('--near', type=int, nargs=2, metavar=('X', 'Y'),
                    help='only branches within 50 px of (X, Y)')
    args = ap.parse_args(argv)

    data = load_segments(args.sheet_id)
    rows: list[dict] = []
    for seg in data.get('segments', []):
        rows.extend(t_branch_starts(seg))

    if args.singles_only:
        rows = [r for r in rows if r['is_single_branch']]
    if args.near:
        nx, ny = args.near
        rows = [r for r in rows
                if abs(r['x'] - nx) <= 50 and abs(r['y'] - ny) <= 50]

    if not rows:
        print('(no matching T-branch starts)')
        return 0

    print(f'{"seed":35} {"x":>5} {"y":>5} {"dir":>5} {"step":>6}'
          f' {"n@step":>7} {"discard@step":>13} kind')
    for r in rows:
        kind = 'SINGLE' if r['is_single_branch'] else f"X{r['n_branches_at_step']}-way"
        print(f'{r["seed_id"]:35} {r["x"]:>5} {r["y"]:>5} {r["dir"]:>5} '
              f'{r["step"]:>6} {r["n_branches_at_step"]:>7} '
              f'{r["n_discarded_at_step"]:>13} {kind}')

    n_total = len(rows)
    n_single = sum(1 for r in rows if r['is_single_branch'])
    print(f'\n{n_single}/{n_total} are single-branch T-junctions'
          f' (the rest are 2+ way crossings).')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
