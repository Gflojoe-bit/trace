#!/usr/bin/env python3
"""
End-to-end: trace every template → segments.json → mapper → nets.json + render.

Runs both the tracer and the mapper for one sheet. Convenience wrapper so
callers don't have to invoke trace_all_templates.py and mapper.py separately.

Usage:
  python3 map_all_templates.py \
      --image  pipeline_500dpi/10_sheet_102.png \
      --csv    pipeline_500dpi/10_sheet_102_paragraphs.csv \
      --outdir extraction_sheet_102

Produces, inside outdir:
  all_templates_trace.png   (per-seed-colour trace visualisation)
  segments.json             (raw tracer output, per-seed)
  nets.json                 (mapper output, connected components)
  nets.png                  (net-coloured visualisation)
"""
import argparse
import subprocess
import sys
from pathlib import Path


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('--image',  required=True)
    ap.add_argument('--csv',    required=True)
    ap.add_argument('--outdir', required=True)
    ap.add_argument('--also-copy-to', default=None,
                    help='Optional second directory to copy all outputs into '
                         '(for persisting to main repo alongside worktree).')
    args = ap.parse_args()

    here = Path(__file__).parent
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    trace_png     = outdir / 'all_templates_trace.png'
    segments_json = outdir / 'segments.json'
    nets_json     = outdir / 'nets.json'
    nets_png      = outdir / 'nets.png'

    print(f'[1/2] Running tracer → {segments_json}')
    rc = subprocess.call([
        sys.executable, str(here / 'trace_all_templates.py'),
        '--image',  args.image,
        '--csv',    args.csv,
        '--output', str(trace_png),
        '--segments-json', str(segments_json),
    ])
    if rc != 0:
        sys.exit(rc)

    print(f'\n[2/2] Running mapper → {nets_json}')
    rc = subprocess.call([
        sys.executable, str(here / 'mapper.py'),
        '--segments', str(segments_json),
        '--nets',     str(nets_json),
        '--render',   str(nets_png),
    ])
    if rc != 0:
        sys.exit(rc)

    if args.also_copy_to:
        mirror = Path(args.also_copy_to)
        mirror.mkdir(parents=True, exist_ok=True)
        import shutil
        for f in (trace_png, segments_json, nets_json, nets_png):
            if f.exists():
                shutil.copy2(f, mirror / f.name)
        print(f'\nMirrored outputs to: {mirror}')


if __name__ == '__main__':
    main()
