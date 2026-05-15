#!/usr/bin/env python3
"""
Dump every T-branch start the tracer recorded on a sheet to a JSON
file (one record per branch position), for downstream filtering.

A "T-branch start" is the position where a perpendicular wire branched
off a primary trace's main path.  Each primary trace exposes its
recorded branches as `r['branches'] = [{x, y, dir, label}, ...]` and
emits a `branch` event at the same step (see
`trace/trace_from_seed.py:1303` / `:1307`).

Reads:  extraction/<sheet_id>/segments.json
Writes: extraction/<sheet_id>/t_branches.json

Each output record:
    {
      "x": int,                # branch position (on perpendicular wire)
      "y": int,
      "dir": "up|down|left|right",
      "seed_id": str,          # primary trace that recorded this branch
      "step": int,             # tracer step where it was recorded
      "kind": "SINGLE|XN-way", # 1 vs 2+ branches at the same step
      "n_branches_at_step": int,
      "n_discarded_at_step": int  # stub probes that fired at same step
    }

By default only single-branch T-junctions are dumped — crossings are
typically covered by other primary seeds and don't need pass-2
follow-ups.  Use --all to include them.

Usage:
    python3 scripts/dump_t_branches.py 10_sheet_101
    python3 scripts/dump_t_branches.py 11_sheet_15 --all
    python3 scripts/dump_t_branches.py 10_sheet_101 --output /tmp/x.json
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path


EXTRACTION = Path('/Users/josephgorenflo/Documents/traceagentmain/extraction')


def collect_t_branches(data: dict, singles_only: bool) -> list[dict]:
    out: list[dict] = []
    for seg in data.get('segments', []):
        sid = seg.get('seed_id', '?')
        events = seg.get('events', [])
        branches = seg.get('branches', [])

        branch_events = [ev for ev in events if ev.get('type') == 'branch']
        discarded = [ev for ev in events
                     if ev.get('type') == 'branch_discarded']
        step_branch_count = Counter(ev['step'] for ev in branch_events)
        step_discard_count = Counter(ev['step'] for ev in discarded)

        for i, b in enumerate(branches):
            if i >= len(branch_events):
                break
            step = branch_events[i]['step']
            n_at_step = step_branch_count[step]
            if singles_only and n_at_step != 1:
                continue
            kind = 'SINGLE' if n_at_step == 1 else f'X{n_at_step}-way'
            out.append({
                'x': b.get('x'),
                'y': b.get('y'),
                'dir': b.get('dir'),
                'seed_id': sid,
                'step': step,
                'kind': kind,
                'n_branches_at_step': n_at_step,
                'n_discarded_at_step': step_discard_count.get(step, 0),
            })
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('sheet_id', help='e.g. 10_sheet_101')
    ap.add_argument('--all', action='store_true',
                    help='include 2+ way crossings (default: singles only)')
    ap.add_argument('--output', type=Path,
                    help='output path (default: extraction/<sheet>/t_branches.json)')
    args = ap.parse_args(argv)

    seg_path = EXTRACTION / args.sheet_id / 'segments.json'
    if not seg_path.exists():
        print(f'ERR: no segments.json at {seg_path}', file=sys.stderr)
        return 2

    data = json.loads(seg_path.read_text())
    branches = collect_t_branches(data, singles_only=not args.all)

    out_path = args.output or (EXTRACTION / args.sheet_id / 't_branches.json')
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_doc = {
        'sheet_id': args.sheet_id,
        'singles_only': not args.all,
        'count': len(branches),
        't_branches': branches,
    }
    out_path.write_text(json.dumps(out_doc, indent=2))
    print(f'{len(branches)} T-branch starts → {out_path}')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
