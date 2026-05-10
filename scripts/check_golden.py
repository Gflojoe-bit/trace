#!/usr/bin/env python3
"""
Regression check against golden/ fixtures.

For each sheet listed in golden/manifest.json:
  1. Run pipeline.py --schematic --filter on the source PDF + page
     (assumes catalog has already populated sheet_number; runs catalog
     first if missing)
  2. Run trace/map_all_templates.py to produce segments + nets
  3. Run detect_components.py to produce rectangles
  4. Compare paragraphs / segments / nets / buses / dots / rectangles
     counts to the expected counts.json in the golden folder.

Reports PASS/FAIL per sheet and an overall summary.

Usage:
  python3 scripts/check_golden.py                # run all golden sheets
  python3 scripts/check_golden.py 11_sheet_4     # run a single sheet
  python3 scripts/check_golden.py --skip-pipeline  # use existing CSVs only
"""
from __future__ import annotations

import json
import subprocess
import sys
import csv
from pathlib import Path

# Worktree root: where this script and the pipeline scripts live.
#   scripts/check_golden.py  →  worktree root is one directory up.
REPO = Path(__file__).resolve().parent.parent
GOLDEN = REPO / 'golden'

# Main repo path (shared by all worktrees). Discovered via the common
# .git directory so it works regardless of which worktree we're in.
# Outputs land here so they're visible from one stable location.
def _main_repo() -> Path:
    common_dir = subprocess.run(
        ['git', 'rev-parse', '--git-common-dir'],
        cwd=REPO, capture_output=True, text=True, check=True,
    ).stdout.strip()
    common_path = Path(common_dir)
    if not common_path.is_absolute():
        common_path = (REPO / common_path).resolve()
    return common_path.parent

MAIN_REPO = _main_repo()
SCRATCH = MAIN_REPO / 'extraction'
SCRATCH_PIPELINE = REPO / 'pipeline_500dpi'

PIPELINE_PY = REPO / 'pipeline.py'
TRACE_DRIVER = REPO / 'trace' / 'map_all_templates.py'
RECT_DRIVER = REPO / 'detect_rectangles_scan.py'


def load_manifest() -> dict:
    return json.loads((GOLDEN / 'manifest.json').read_text())


def expected_counts(sheet_id: str) -> dict:
    return json.loads((GOLDEN / sheet_id / 'counts.json').read_text())


def run(cmd: list[str], cwd: Path | None = None) -> int:
    """Run a subprocess, capturing output. Returns rc."""
    result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f'    FAILED: {" ".join(cmd)}')
        print(f'    stderr: {result.stderr.strip()[:500]}')
    return result.returncode


def regenerate(sheet_id: str, pdf: str, page: int, skip_pipeline: bool) -> Path | None:
    """Regenerate outputs for one sheet into SCRATCH/<sheet_id>/. Returns the
    output dir on success, or None on failure."""
    outdir = SCRATCH / sheet_id
    outdir.mkdir(parents=True, exist_ok=True)

    csv_name = f'{sheet_id}_paragraphs.csv'
    img_name = f'{sheet_id}.png'
    csv_path = SCRATCH_PIPELINE / csv_name
    img_path = SCRATCH_PIPELINE / img_name
    # detect_rectangles_scan.py needs the per-page schematic JSON for OCR
    # detection geometry. Pipeline writes it as <pdf-stem>_page_<N>_schematic.json.
    pdf_stem = Path(pdf).stem
    page_json_path = SCRATCH_PIPELINE / f'{pdf_stem}_page_{page}_schematic.json'

    if not skip_pipeline:
        # Use --all (catalog + schematic) so check_golden is self-bootstrapping:
        # the catalog step writes sheet_number into the registry, which the
        # schematic step then looks up. Without --all, a fresh worktree (with
        # the committed registry but no per-page catalog data for the target
        # sheets) errors with "No sheet_number recorded for <pdf> page <N>".
        # Catalog adds ~2 OCR calls per page (~$0.005 extra), well worth the
        # robustness.
        #
        # PDFs are LFS-tracked. In any non-main worktree they exist as
        # 131-byte pointer stubs unless `git lfs pull` was run there. Use
        # MAIN_REPO/<pdf> so we always read from the canonical hydrated
        # copy in the main repo — eliminates per-worktree LFS dependency.
        # `trace_knowledge.json` is NOT LFS-tracked, so REPO/ resolution
        # is fine for it.
        rc = run([
            sys.executable, str(PIPELINE_PY),
            str(MAIN_REPO / pdf),
            '--all', '--filter',
            '--page', str(page),
            '--dpi', '500',
            '--output', str(SCRATCH_PIPELINE),
            '--knowledge', str(REPO / 'trace_knowledge.json'),
        ], cwd=REPO)
        if rc != 0:
            return None

    if not csv_path.exists() or not img_path.exists():
        print(f'    expected outputs missing: {csv_path} / {img_path}')
        return None

    rc = run([
        sys.executable, str(TRACE_DRIVER),
        '--image', str(img_path),
        '--csv',   str(csv_path),
        '--outdir', str(outdir),
    ], cwd=REPO)
    if rc != 0:
        return None

    if not page_json_path.exists():
        print(f'    expected page-json missing: {page_json_path}')
        return None

    rc = run([
        sys.executable, str(RECT_DRIVER),
        '--image',         str(img_path),
        '--segments-json', str(outdir / 'segments.json'),
        '--page-json',     str(page_json_path),
        '--outdir',        str(outdir),
        '--strict',  # drop row/col-mergers + divider-containing outer hulls
    ], cwd=REPO)
    if rc != 0:
        return None

    return outdir


def actual_counts(outdir: Path, sheet_id: str, csv_path: Path) -> dict:
    seg = json.loads((outdir / 'segments.json').read_text())
    nets = json.loads((outdir / 'nets.json').read_text())
    rects = json.loads((outdir / f'{sheet_id}_rectangles.json').read_text())
    n_para = sum(1 for _ in open(csv_path)) - 1
    # detect_rectangles_scan.py marks borderline detections with accepted=False;
    # only count accepted rectangles to keep the baseline meaningful.
    accepted = sum(1 for r in rects['rectangles'] if r.get('accepted', True))
    return {
        'paragraphs': n_para,
        'segments':   len(seg['segments']),
        'nets':       nets['n_nets'],
        'buses':      nets['n_buses'],
        'dots':       nets['n_dots'],
        'rectangles': accepted,
    }


def diff_counts(expected: dict, actual: dict) -> list[str]:
    """Return a list of human-readable mismatch lines. Empty list = match."""
    diffs = []
    for k, want in expected.items():
        got = actual.get(k)
        if got != want:
            sign = '+' if got > want else ''
            diffs.append(f'{k}: expected {want}, got {got} ({sign}{got - want})')
    return diffs


def main(argv: list[str]) -> int:
    skip_pipeline = '--skip-pipeline' in argv
    targets = [a for a in argv[1:] if not a.startswith('-')]

    manifest = load_manifest()
    if targets:
        unknown = [t for t in targets if t not in manifest]
        if unknown:
            print(f'unknown sheet(s): {unknown}')
            print(f'available: {list(manifest)}')
            return 2
        sheets = targets
    else:
        sheets = list(manifest)

    SCRATCH.mkdir(exist_ok=True)
    fails = []
    for sheet_id in sheets:
        spec = manifest[sheet_id]
        print(f'\n[{sheet_id}] {spec["note"]}')
        outdir = regenerate(sheet_id, spec['pdf'], spec['page'], skip_pipeline)
        if outdir is None:
            print(f'  FAIL  could not regenerate')
            fails.append(sheet_id)
            continue
        csv_path = SCRATCH_PIPELINE / f'{sheet_id}_paragraphs.csv'
        actual = actual_counts(outdir, sheet_id, csv_path)
        expected = expected_counts(sheet_id)
        diffs = diff_counts(expected, actual)
        if diffs:
            print(f'  FAIL')
            for d in diffs:
                print(f'    {d}')
            fails.append(sheet_id)
        else:
            print(f'  PASS  {actual}')

    print(f'\n=== summary: {len(sheets) - len(fails)}/{len(sheets)} pass ===')
    if fails:
        print(f'failed sheets: {fails}')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
