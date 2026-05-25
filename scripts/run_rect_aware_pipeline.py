#!/usr/bin/env python3
"""
Orchestrator: full rectangle-aware trace pipeline on one or more sheets.

Stages (per sheet):
    1. trace/map_all_templates.py         → segments.json (primary + pass-2)
    2. detect_rectangles_scan.py          → <sheet>_rectangles.json
    3. scripts/dump_t_branches.py         → t_branches.json
    4. scripts/filter_t_branches_by_rects.py → t_branches_filtered.json
    5. scripts/trace_filtered_t_branches.py → appends pass-3 to segments.json
    6. trace/mapper.py                    → nets.json (re-run on combined)
    7. detect_rectangles_scan.py (re-run) → final rectangles after pass-3 mask

Stage 7 is included because pass-3 traces add wire mask coverage that
can change which rectangle candidates the strict filter accepts.

Outputs land in extraction/<sheet_id>/ as usual.

Usage:
    python3 scripts/run_rect_aware_pipeline.py 10_sheet_101
    python3 scripts/run_rect_aware_pipeline.py --all
    python3 scripts/run_rect_aware_pipeline.py --only 11_sheet_4 11_sheet_15
    python3 scripts/run_rect_aware_pipeline.py 10_sheet_101 --skip-primary
        (skip stage 1; reuse existing segments.json)
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path


REPO = Path(__file__).resolve().parent.parent          # trace-fixes worktree
MAIN_REPO = Path('/Users/josephgorenflo/Documents/traceagentmain')
EXTRACTION = MAIN_REPO / 'extraction'
PIPELINE_500 = (MAIN_REPO / '.claude' / 'worktrees'
                / 'pipeline-generalize' / 'pipeline_500dpi')

ALL_SHEETS = [
    '10_sheet_101', '10_sheet_102', '10_sheet_103',
    '11_sheet_1',  '11_sheet_2',  '11_sheet_3',
    '11_sheet_4',  '11_sheet_5',  '11_sheet_6',
    '11_sheet_7',  '11_sheet_8',  '11_sheet_9',
    '11_sheet_10', '11_sheet_11', '11_sheet_12',
    '11_sheet_13', '11_sheet_14', '11_sheet_15',
    '11_sheet_16', '11_sheet_17', '11_sheet_18',
    '11_sheet_19', '11_sheet_20',
]


def page_json_for(sheet_id: str) -> Path:
    """Map e.g. '10_sheet_101' → 'pipeline_500dpi/10_page_1_schematic.json'."""
    m = re.match(r'(\d+)_sheet_(\d+)', sheet_id)
    if not m:
        raise ValueError(f'bad sheet_id {sheet_id}')
    pdf, sheet_num = m.group(1), int(m.group(2))
    # Section 10 has 3 sheets (101,102,103) on pages 1,2,3
    if pdf == '10':
        page = sheet_num - 100
    else:
        page = sheet_num
    return PIPELINE_500 / f'{pdf}_page_{page}_schematic.json'


def run(cmd: list[str], desc: str) -> int:
    print(f'    → {desc}')
    rc = subprocess.run(cmd, capture_output=True, text=True)
    if rc.returncode != 0:
        print(f'        FAILED rc={rc.returncode}')
        if rc.stderr:
            print(f'        stderr: {rc.stderr.strip()[:500]}')
        if rc.stdout:
            print(f'        stdout: {rc.stdout.strip()[:500]}')
    return rc.returncode


def run_sheet(sheet_id: str, skip_primary: bool) -> bool:
    """Returns True on success."""
    img = PIPELINE_500 / f'{sheet_id}.png'
    csv = PIPELINE_500 / f'{sheet_id}_paragraphs.csv'
    outdir = EXTRACTION / sheet_id
    page_json = page_json_for(sheet_id)

    for p in (img, csv, page_json):
        if not p.exists():
            print(f'  ERR: missing {p}')
            return False

    print(f'[{sheet_id}]')

    if not skip_primary:
        if run([sys.executable, str(REPO / 'trace' / 'map_all_templates.py'),
                '--image', str(img), '--csv', str(csv),
                '--outdir', str(outdir)],
               'stage 1: primary trace + pass-2'):
            return False

    if run([sys.executable, str(REPO / 'detect_rectangles_scan.py'),
            '--image', str(img),
            '--segments-json', str(outdir / 'segments.json'),
            '--page-json', str(page_json),
            '--outdir', str(outdir), '--strict'],
           'stage 2: rectangle detection (initial)'):
        return False

    if run([sys.executable, str(REPO / 'scripts' / 'dump_t_branches.py'),
            sheet_id],
           'stage 3: dump T-branch starts'):
        return False

    if run([sys.executable, str(REPO / 'scripts' / 'filter_t_branches_by_rects.py'),
            sheet_id],
           'stage 4: filter T-branches against rectangles'):
        return False

    if run([sys.executable, str(REPO / 'scripts' / 'trace_filtered_t_branches.py'),
            sheet_id, '--skip-empty'],
           'stage 5: pass-3 trace from filtered seeds'):
        return False

    if run([sys.executable, str(REPO / 'trace' / 'mapper.py'),
            '--segments', str(outdir / 'segments.json'),
            '--nets',     str(outdir / 'nets.json'),
            '--render',   str(outdir / 'nets.png'),
            '--enriched', str(outdir / 'segments_enriched.json')],
           'stage 6: mapper (re-run after pass-3)'):
        return False

    if run([sys.executable, str(REPO / 'detect_rectangles_scan.py'),
            '--image', str(img),
            '--segments-json', str(outdir / 'segments.json'),
            '--page-json', str(page_json),
            '--outdir', str(outdir), '--strict'],
           'stage 7: rectangle detection (final, after pass-3 mask)'):
        return False

    return True


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument('--all', action='store_true',
                   help='run all 18 sheets')
    g.add_argument('--only', nargs='+', metavar='SHEET',
                   help='run a subset (e.g. --only 11_sheet_4 11_sheet_15)')
    ap.add_argument('sheet_id', nargs='?',
                    help='single sheet (e.g. 10_sheet_101)')
    ap.add_argument('--skip-primary', action='store_true',
                    help='reuse existing segments.json; start from stage 2')
    args = ap.parse_args(argv)

    if args.all:
        sheets = ALL_SHEETS
    elif args.only:
        sheets = args.only
    elif args.sheet_id:
        sheets = [args.sheet_id]
    else:
        ap.error('specify sheet_id, --all, or --only')

    fails: list[str] = []
    for s in sheets:
        ok = run_sheet(s, skip_primary=args.skip_primary)
        if not ok:
            fails.append(s)

    print(f'\n=== summary: {len(sheets) - len(fails)}/{len(sheets)} OK ===')
    if fails:
        print(f'failed: {fails}')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
