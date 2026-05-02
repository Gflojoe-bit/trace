#!/usr/bin/env python3
"""Measure runs and gaps in the residual binary map.

For each row and each column, find every contiguous ink run (no gap bridging)
and every gap between runs. Dump the distributions so we can pick exact
thresholds (MIN_LINE_LEN, MAX_GAP) from real numbers instead of guesses.

Usage:
  python3 measure_residual.py --residual <path> --outdir <dir>
"""
import argparse
import json
from pathlib import Path
from collections import Counter

import cv2
import numpy as np


def runs_and_gaps_along_axis(binary, axis):
    """For each line along the axis, return (runs, gaps) lists.
    axis=0 -> per column (vertical runs).
    axis=1 -> per row (horizontal runs).
    """
    H, W = binary.shape
    all_runs = []
    all_gaps = []
    line_count = W if axis == 0 else H
    for i in range(line_count):
        if axis == 0:
            ink = np.flatnonzero(binary[:, i])
        else:
            ink = np.flatnonzero(binary[i, :])
        if ink.size == 0:
            continue
        # contiguous runs on consecutive integers
        diffs = np.diff(ink)
        # run starts where diff > 1
        run_starts_idx = np.concatenate(([0], np.where(diffs > 1)[0] + 1))
        run_ends_idx = np.concatenate((np.where(diffs > 1)[0], [len(ink) - 1]))
        for s, e in zip(run_starts_idx, run_ends_idx):
            length = int(ink[e] - ink[s] + 1)
            all_runs.append(length)
        # gaps between consecutive runs (only the inter-run gap, not leading/trailing)
        for k in range(len(run_starts_idx) - 1):
            gap = int(ink[run_starts_idx[k + 1]] - ink[run_ends_idx[k]] - 1)
            if gap > 0:
                all_gaps.append(gap)
    return all_runs, all_gaps


def histogram_buckets(values, edges):
    """Count how many values fall in each [edges[i], edges[i+1]) bucket."""
    counts = [0] * (len(edges) - 1)
    for v in values:
        for i in range(len(edges) - 1):
            if edges[i] <= v < edges[i + 1]:
                counts[i] += 1
                break
        else:
            if v >= edges[-1]:
                counts[-1] += 1
    return counts


def summarize(values, name):
    if not values:
        return {'name': name, 'count': 0}
    arr = np.asarray(values)
    return {
        'name': name,
        'count': int(arr.size),
        'min': int(arr.min()),
        'max': int(arr.max()),
        'mean': round(float(arr.mean()), 1),
        'median': int(np.median(arr)),
        'p25': int(np.percentile(arr, 25)),
        'p75': int(np.percentile(arr, 75)),
        'p90': int(np.percentile(arr, 90)),
        'p95': int(np.percentile(arr, 95)),
        'p99': int(np.percentile(arr, 99)),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--residual', required=True,
                    help='Path to residual binary PNG (white=ink, black=blank).')
    ap.add_argument('--outdir', required=True)
    args = ap.parse_args()

    img = cv2.imread(args.residual, cv2.IMREAD_GRAYSCALE)
    if img is None:
        raise SystemExit(f'cv2.imread failed: {args.residual}')
    binary = (img > 127).astype(np.uint8)
    H, W = binary.shape

    h_runs, h_gaps = runs_and_gaps_along_axis(binary, axis=1)  # per row
    v_runs, v_gaps = runs_and_gaps_along_axis(binary, axis=0)  # per column

    edges_short = [0, 5, 10, 15, 20, 30, 50, 75, 100, 150, 250, 500, 1000, 5000]

    out = {
        'image': str(args.residual),
        'shape': [H, W],
        'h_runs': summarize(h_runs, 'horizontal-run lengths (per-row contiguous ink)'),
        'h_gaps': summarize(h_gaps, 'horizontal-gap lengths (per-row inter-run gaps)'),
        'v_runs': summarize(v_runs, 'vertical-run lengths (per-column contiguous ink)'),
        'v_gaps': summarize(v_gaps, 'vertical-gap lengths (per-column inter-run gaps)'),
        'h_run_histogram_buckets': edges_short,
        'h_run_histogram_counts': histogram_buckets(h_runs, edges_short),
        'h_gap_histogram_counts': histogram_buckets(h_gaps, edges_short),
        'v_run_histogram_counts': histogram_buckets(v_runs, edges_short),
        'v_gap_histogram_counts': histogram_buckets(v_gaps, edges_short),
    }

    out_dir = Path(args.outdir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / 'residual_measurements.json'
    out_path.write_text(json.dumps(out, indent=2))
    print(f'Saved: {out_path}')

    # Also print key summary to stdout (text only, no images).
    print('\nHorizontal runs (per row, no gap bridging):')
    print(f'  count={out["h_runs"]["count"]} '
          f'min={out["h_runs"]["min"]} median={out["h_runs"]["median"]} '
          f'p90={out["h_runs"]["p90"]} p99={out["h_runs"]["p99"]} '
          f'max={out["h_runs"]["max"]}')
    print('Horizontal gaps:')
    print(f'  count={out["h_gaps"]["count"]} '
          f'min={out["h_gaps"]["min"]} median={out["h_gaps"]["median"]} '
          f'p90={out["h_gaps"]["p90"]} p99={out["h_gaps"]["p99"]} '
          f'max={out["h_gaps"]["max"]}')
    print('Vertical runs:')
    print(f'  count={out["v_runs"]["count"]} '
          f'min={out["v_runs"]["min"]} median={out["v_runs"]["median"]} '
          f'p90={out["v_runs"]["p90"]} p99={out["v_runs"]["p99"]} '
          f'max={out["v_runs"]["max"]}')
    print('Vertical gaps:')
    print(f'  count={out["v_gaps"]["count"]} '
          f'min={out["v_gaps"]["min"]} median={out["v_gaps"]["median"]} '
          f'p90={out["v_gaps"]["p90"]} p99={out["v_gaps"]["p99"]} '
          f'max={out["v_gaps"]["max"]}')


if __name__ == '__main__':
    main()
