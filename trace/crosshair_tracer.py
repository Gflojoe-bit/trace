#!/usr/bin/env python3
"""
Crosshair Wire Tracer

Template:
  - Circle: 26px diameter (13px radius) — junction/fill detector
  - 4 sensor tips: 5px beyond circle edge — directional probes
  - Sensors inside circle for fill detection

Rules:
  1. Start crosshair at wire seed
  2. Forward sensor detects dark pixels → move forward
  3. Forward tip reaches end of wire → edge-find into lighter pixels
  4. Circle 97% full of dark pixels → DOT JUNCTION:
     - Use sensors to determine exit paths
     - Probe each perpendicular path:
       * Dead-ends within 100px (even if it turns) → dashed boundary, DISCARD
       * Continues past 100px (or turns and keeps going) → real wire, FOLLOW
  5. Not a dot junction → edge-find to next horizontal/vertical line:
     - Run branch sensors till they reach the edge
     - Determine corner or T-junction
     - Use edge + branch sensors to calculate center of next line
     - Continue tracing

Usage:
  python3 crosshair_tracer.py \
    --image extraction_results/10_sheet_101_500dpi.png \
    --text-csv extraction_results/10_sheet_101_text_500dpi.csv \
    --output extraction_results/10_sheet_101_crosshair_trace.json \
    --visualize
"""

import cv2
import numpy as np
import json
import csv
import argparse
from pathlib import Path
from typing import List, Dict, Tuple, Set


# =============================================================================
# Crosshair Template Constants
# =============================================================================

CIRCLE_DIAMETER = 26
CIRCLE_RADIUS = CIRCLE_DIAMETER // 2  # 13px
TIP_LENGTH = 7  # 7px beyond circle
TIP_REACH = CIRCLE_RADIUS + TIP_LENGTH  # 20px total from center

DOT_DIAMETER = 20
DOT_RADIUS = DOT_DIAMETER // 2  # 10px
DOT_FILL_THRESHOLD = 0.97  # 97% dark in dot circle = dot junction
DOT_QUADRANT_MIN = 0.25  # min quadrant fill on 26px circle — large dots 73%, small dots 34%, crossings 0%
DEAD_END_MAX_PX = 100  # perp paths that dead-end within 100px = boundary, discard

# Forward commit: 5 consecutive fwd-dead steps = wire ended, no more recovery
FWD_COMMIT_STEPS = 5

# Diagonal (switch blade) detection
# fwd dead 10+ consecutive steps, drift 3+ px, arms silent → diagonal stop
DIAG_DEAD_STEPS = 10
DIAG_DRIFT_MIN = 3

# Direction vectors
DIR_DX = {'up': 0, 'down': 0, 'left': -1, 'right': 1}
DIR_DY = {'up': -1, 'down': 1, 'left': 0, 'right': 0}
OPPOSITE = {'up': 'down', 'down': 'up', 'left': 'right', 'right': 'left'}
PERPS = {'up': ('left', 'right'), 'down': ('left', 'right'),
         'left': ('up', 'down'), 'right': ('up', 'down')}
ORIENT = {'up': 'V', 'down': 'V', 'left': 'H', 'right': 'H'}


# =============================================================================
# Crosshair Template
# =============================================================================

class Crosshair:
    """
    The crosshair sensor.

                [tip 5px]
                    |
          ---[  circle 26d  ]---
    [tip 5px]       |        [tip 5px]
                [tip 5px]

    circle_mask: precomputed boolean mask for fill detection
    """

    def __init__(self):
        # Build circle mask (27x27 so center pixel exists)
        d = CIRCLE_RADIUS * 2 + 1
        self.mask = np.zeros((d, d), dtype=bool)
        c = CIRCLE_RADIUS
        for y in range(d):
            for x in range(d):
                if (x - c) ** 2 + (y - c) ** 2 <= CIRCLE_RADIUS ** 2:
                    self.mask[y, x] = True
        self.pixel_count = int(np.sum(self.mask))

        # Build dot mask (21x21, 20px diameter for dot junction detection)
        dd = DOT_RADIUS * 2 + 1
        self.dot_mask = np.zeros((dd, dd), dtype=bool)
        dc = DOT_RADIUS
        for y in range(dd):
            for x in range(dd):
                if (x - dc) ** 2 + (y - dc) ** 2 <= DOT_RADIUS ** 2:
                    self.dot_mask[y, x] = True
        self.dot_pixel_count = int(np.sum(self.dot_mask))

        # Build quadrant masks on the 26px circle (for real dot vs line crossing)
        # 4 corner quadrants excluding the cross axes (±3px from center)
        self.quad_masks = {}
        for qname, (xsign, ysign) in [('TL',(-1,-1)),('TR',(1,-1)),('BL',(-1,1)),('BR',(1,1))]:
            qmask = np.zeros((d, d), dtype=bool)
            for y in range(d):
                for x in range(d):
                    if (x - c) ** 2 + (y - c) ** 2 <= CIRCLE_RADIUS ** 2:
                        dx = x - c
                        dy = y - c
                        if abs(dx) <= 3 or abs(dy) <= 3:
                            continue  # skip cross axes
                        if dx * xsign > 0 and dy * ysign > 0:
                            qmask[y, x] = True
            self.quad_masks[qname] = qmask

    def circle_fill(self, binary, cx, cy):
        """What fraction of the circle is dark pixels? Returns 0.0-1.0."""
        H, W = binary.shape
        r = CIRCLE_RADIUS
        d = r * 2 + 1

        # Region bounds in image
        iy0, iy1 = max(0, cy - r), min(H, cy + r + 1)
        ix0, ix1 = max(0, cx - r), min(W, cx + r + 1)

        # Corresponding bounds in mask
        my0 = iy0 - (cy - r)
        mx0 = ix0 - (cx - r)
        my1 = my0 + (iy1 - iy0)
        mx1 = mx0 + (ix1 - ix0)

        if iy0 >= iy1 or ix0 >= ix1:
            return 0.0

        region = binary[iy0:iy1, ix0:ix1]
        mask_slice = self.mask[my0:my1, mx0:mx1]

        dark = int(np.sum((region > 0) & mask_slice))
        total = int(np.sum(mask_slice))
        return dark / total if total > 0 else 0.0

    def dot_fill(self, binary, cx, cy):
        """What fraction of the 20px dot circle is dark? Returns 0.0-1.0."""
        H, W = binary.shape
        r = DOT_RADIUS
        d = r * 2 + 1

        iy0, iy1 = max(0, cy - r), min(H, cy + r + 1)
        ix0, ix1 = max(0, cx - r), min(W, cx + r + 1)

        my0 = iy0 - (cy - r)
        mx0 = ix0 - (cx - r)
        my1 = my0 + (iy1 - iy0)
        mx1 = mx0 + (ix1 - ix0)

        if iy0 >= iy1 or ix0 >= ix1:
            return 0.0

        region = binary[iy0:iy1, ix0:ix1]
        mask_slice = self.dot_mask[my0:my1, mx0:mx1]

        dark = int(np.sum((region > 0) & mask_slice))
        total = int(np.sum(mask_slice))
        return dark / total if total > 0 else 0.0

    def is_real_dot(self, binary, cx, cy):
        """Check if a dot (20px triggered) is a real filled dot vs a line crossing.
        Uses 26px circle quadrant fill — real dot has all quadrants >= 60%,
        line crossing has empty corners (min quadrant < 60%).
        Returns True if real dot."""
        H, W = binary.shape
        r = CIRCLE_RADIUS
        d = r * 2 + 1

        iy0, iy1 = max(0, cy - r), min(H, cy + r + 1)
        ix0, ix1 = max(0, cx - r), min(W, cx + r + 1)
        my0 = iy0 - (cy - r)
        mx0 = ix0 - (cx - r)
        my1 = my0 + (iy1 - iy0)
        mx1 = mx0 + (ix1 - ix0)

        if iy0 >= iy1 or ix0 >= ix1:
            return False

        region = binary[iy0:iy1, ix0:ix1]

        for qname, qmask in self.quad_masks.items():
            qslice = qmask[my0:my1, mx0:mx1]
            total = int(np.sum(qslice))
            if total == 0:
                continue
            dark = int(np.sum((region > 0) & qslice))
            if dark / total < DOT_QUADRANT_MIN:
                return False  # empty corner = line crossing
        return True

    def tip(self, binary, cx, cy, direction):
        """Sample the 7px arm extending from circle edge in given direction.
        1 pixel wide — thinner than the wire. Returns fill fraction 0.0-1.0."""
        H, W = binary.shape
        r = CIRCLE_RADIUS
        count = 0
        dark = 0

        for i in range(r + 1, r + TIP_LENGTH + 1):
            nx = cx + DIR_DX[direction] * i
            ny = cy + DIR_DY[direction] * i
            if 0 <= nx < W and 0 <= ny < H:
                count += 1
                if binary[ny, nx] > 0:
                    dark += 1

        return dark / count if count > 0 else 0.0

    def forward_and_perps(self, binary, cx, cy, direction):
        """Sample forward + 2 perpendicular arms (no rear). Returns dict."""
        p1, p2 = PERPS[direction]
        return {
            'forward': self.tip(binary, cx, cy, direction),
            'left': self.tip(binary, cx, cy, p1),
            'right': self.tip(binary, cx, cy, p2),
        }


# =============================================================================
# Wire center finder
# =============================================================================

def find_center(binary, x, y, orient, scan=15):
    """Find the center of the wire at (x,y) by scanning perpendicular."""
    H, W = binary.shape
    if orient == 'V':
        lo, hi = max(0, x - scan), min(W, x + scan + 1)
        row = binary[y, lo:hi]
        if np.any(row > 0):
            cols = np.where(row > 0)[0]
            return lo + int(np.mean(cols)), y
    else:
        lo, hi = max(0, y - scan), min(H, y + scan + 1)
        col = binary[lo:hi, x]
        if np.any(col > 0):
            rows = np.where(col > 0)[0]
            return x, lo + int(np.mean(rows))
    return x, y


# =============================================================================
# Edge-find: creep forward to find where the wire ends
# =============================================================================

def edge_find(binary, cx, cy, direction, max_steps=30, scan=5):
    """
    Creep forward in `direction` to find the edge of the wire.
    Returns (x, y) of the last dark pixel — the edge.
    """
    H, W = binary.shape
    dx, dy = DIR_DX[direction], DIR_DY[direction]
    last_x, last_y = cx, cy

    for step in range(1, max_steps + 1):
        nx = cx + dx * step
        ny = cy + dy * step
        if not (0 <= nx < W and 0 <= ny < H):
            break

        # Scan perpendicular to see if wire is still present
        if dy != 0:  # moving vertical, scan horizontal
            lo, hi = max(0, nx - scan), min(W, nx + scan + 1)
            dark = np.any(binary[ny, lo:hi] > 0)
        else:  # moving horizontal, scan vertical
            lo, hi = max(0, ny - scan), min(H, ny + scan + 1)
            dark = np.any(binary[lo:hi, nx] > 0)

        if dark:
            last_x, last_y = nx, ny
        else:
            break

    return last_x, last_y


# =============================================================================
# Probe path: follow a perpendicular path to test if real or boundary dash
# =============================================================================

def probe_path(binary, sx, sy, direction, max_dist=DEAD_END_MAX_PX, scan=5):
    """
    Follow a path from (sx, sy) in `direction`. Path can turn corners.
    Returns (is_real, distance).
      - is_real=True if path goes beyond max_dist (real wire)
      - is_real=False if path dead-ends within max_dist (boundary dash)
    """
    H, W = binary.shape
    x, y = sx, sy
    cur_dir = direction
    total = 0
    max_gap = 8

    while total < max_dist:
        dx, dy = DIR_DX[cur_dir], DIR_DY[cur_dir]
        gap = 0
        advanced = False

        for step in range(1, max_dist - total + 1):
            nx = x + dx * step
            ny = y + dy * step

            if not (0 <= nx < W and 0 <= ny < H):
                total += step
                return (total >= max_dist, total)

            if dy != 0:
                lo, hi = max(0, nx - scan), min(W, nx + scan + 1)
                dark = np.any(binary[ny, lo:hi] > 0)
            else:
                lo, hi = max(0, ny - scan), min(H, ny + scan + 1)
                dark = np.any(binary[lo:hi, nx] > 0)

            if dark:
                x, y = nx, ny
                total += step
                gap = 0
                advanced = True
                break
            else:
                gap += 1
                if gap > max_gap:
                    total += step
                    break

        if not advanced:
            # For loop ran out without breaking — either gap exceeded or
            # range was too short to ever exceed gap. Either way we're
            # not advancing, so we need to either turn or give up.
            if gap > max_gap:
                # Try turning — path can turn before 100px
                turned = False
                for turn_dir in PERPS[cur_dir]:
                    tdx, tdy = DIR_DX[turn_dir], DIR_DY[turn_dir]
                    for d in range(3, 30):
                        tnx = x + tdx * d
                        tny = y + tdy * d
                        if not (0 <= tnx < W and 0 <= tny < H):
                            break
                        if tdy != 0:
                            lo, hi = max(0, tnx - scan), min(W, tnx + scan + 1)
                            dark = np.any(binary[tny, lo:hi] > 0)
                        else:
                            lo, hi = max(0, tny - scan), min(H, tny + scan + 1)
                            dark = np.any(binary[lo:hi, tnx] > 0)
                        if dark:
                            x, y = tnx, tny
                            total += d
                            cur_dir = turn_dir
                            turned = True
                            break
                    if turned:
                        break

                if not turned:
                    # True dead end
                    return (False, total)
            else:
                # Range exhausted without exceeding max_gap and without
                # advancing. Force-terminate to avoid infinite loop.
                return (False, total)

    return (True, total)


# =============================================================================
# Main trace loop
# =============================================================================

def trace(binary, start_x, start_y, start_dir, ch, traced, results,
          max_depth=20, depth=0):
    """
    Trace a wire from a seed using the crosshair.

    Rules:
    1. Forward sensor dark → move forward
    2. Forward tip loses signal → edge-find
    3. Circle 97% dark → dot junction (probe perps, filter <100px dead-ends)
    4. Not dot → edge-find to next line, branch sensors detect corner/T,
       calculate next line center
    """
    if depth > max_depth:
        return

    H, W = binary.shape
    x, y = start_x, start_y
    direction = start_dir
    path = [(x, y)]

    # Dedup check
    gk = (x // 10, y // 10, direction)
    if gk in traced:
        return
    traced.add(gk)

    for _ in range(3000):  # safety limit

        # --- Check circle fill → dot junction ---
        fill = ch.circle_fill(binary, x, y)

        if fill >= DOT_FILL_THRESHOLD:
            # === DOT JUNCTION ===
            junc = {'x': x, 'y': y, 'fill': round(fill, 3), 'paths': []}

            for probe_dir in ('up', 'down', 'left', 'right'):
                if probe_dir == OPPOSITE[direction]:
                    continue  # don't go back where we came from

                if ch.tip(binary, x, y, probe_dir) < 0.4:
                    continue  # no wire this way

                # Start probe just outside the circle
                pdx = DIR_DX[probe_dir]
                pdy = DIR_DY[probe_dir]
                px = x + pdx * (CIRCLE_RADIUS + 1)
                py = y + pdy * (CIRCLE_RADIUS + 1)

                is_real, dist = probe_path(binary, px, py, probe_dir)

                if is_real:
                    junc['paths'].append(probe_dir)
                else:
                    results['discarded'] += 1

            results['junctions'].append(junc)

            # Save segment up to junction
            if len(path) >= 5:
                results['segments'].append({
                    'path': path[:],
                    'orient': ORIENT[direction],
                    'end': 'junction',
                })

            # Branch into valid exit paths
            for exit_dir in junc['paths']:
                edx, edy = DIR_DX[exit_dir], DIR_DY[exit_dir]
                bx = x + edx * TIP_REACH
                by = y + edy * TIP_REACH
                if 0 <= bx < W and 0 <= by < H:
                    bx, by = find_center(binary, bx, by, ORIENT[exit_dir])
                    trace(binary, bx, by, exit_dir, ch, traced, results,
                          max_depth, depth + 1)
            return

        # --- Forward sensor check ---
        fwd = ch.tip(binary, x, y, direction)

        if fwd >= 0.4:
            # Move forward one pixel
            nx = x + DIR_DX[direction]
            ny = y + DIR_DY[direction]
            if not (0 <= nx < W and 0 <= ny < H):
                break

            nx, ny = find_center(binary, nx, ny, ORIENT[direction])

            gk = (nx // 10, ny // 10, direction)
            if gk in traced:
                break
            traced.add(gk)

            x, y = nx, ny
            path.append((x, y))
            continue

        # --- Forward tip lost signal → edge-find ---
        ex, ey = edge_find(binary, x, y, direction)
        if (ex, ey) != (x, y):
            x, y = ex, ey
            path.append((x, y))

        # --- At the edge: run branch sensors for corner/T ---
        p1, p2 = PERPS[direction]
        t1 = ch.tip(binary, x, y, p1)
        t2 = ch.tip(binary, x, y, p2)

        has_p1 = t1 >= 0.4
        has_p2 = t2 >= 0.4

        if not has_p1 and not has_p2:
            # Dead end — no perpendicular wires
            break

        # Save current segment
        if len(path) >= 5:
            end_type = 'T' if (has_p1 and has_p2) else 'corner'
            results['segments'].append({
                'path': path[:],
                'orient': ORIENT[direction],
                'end': end_type,
            })

        if has_p1 and has_p2:
            # === T-JUNCTION ===
            results['corners'].append((x, y))

            for turn_dir in (p1, p2):
                tdx, tdy = DIR_DX[turn_dir], DIR_DY[turn_dir]
                bx = x + tdx * (CIRCLE_RADIUS + 1)
                by = y + tdy * (CIRCLE_RADIUS + 1)
                if 0 <= bx < W and 0 <= by < H:
                    bx, by = find_center(binary, bx, by, ORIENT[turn_dir])
                    trace(binary, bx, by, turn_dir, ch, traced, results,
                          max_depth, depth + 1)
            return

        # === CORNER ===
        turn_dir = p1 if has_p1 else p2
        results['corners'].append((x, y))

        # Use edge + branch sensors to calculate center of next line
        tdx, tdy = DIR_DX[turn_dir], DIR_DY[turn_dir]
        step_x = x + tdx * (CIRCLE_RADIUS + 1)
        step_y = y + tdy * (CIRCLE_RADIUS + 1)

        if not (0 <= step_x < W and 0 <= step_y < H):
            break

        cx, cy = find_center(binary, step_x, step_y, ORIENT[turn_dir])

        # Continue tracing in new direction
        x, y = cx, cy
        direction = turn_dir
        path = [(x, y)]

        gk = (x // 10, y // 10, direction)
        if gk in traced:
            return
        traced.add(gk)

    # End — save final segment
    if len(path) >= 5:
        results['segments'].append({
            'path': path[:],
            'orient': ORIENT[direction],
            'end': 'dead_end',
        })


# =============================================================================
# CB Seed generation (the only external dependency)
# =============================================================================

CB_WIRE_DX = [191, 257, 323]  # L1, L2, L3 at true 500 DPI (5848x4132)
CB_TOP_DY = 41   # top seeds: below -CB label
CB_BOT_DY = 130  # bottom seeds: below -CB label


def find_labels(csv_path, prefix):
    """Find labels matching a prefix in the text CSV."""
    labels = []
    with open(csv_path, 'r') as f:
        reader = csv.DictReader(f)
        for row in reader:
            text = row['text'].strip()
            if text.startswith(prefix):
                labels.append({
                    'text': text,
                    'x': int(row['x']),
                    'y': int(row['y']),
                })
    return labels


def cb_seeds(labels):
    """Generate 6 seed points per CB label. Returns [(x, y, direction), ...]."""
    seeds = []
    for lb in labels:
        lx, ly = lb['x'], lb['y']
        for dx in CB_WIRE_DX:
            seeds.append((lx + dx, ly + CB_TOP_DY, 'up'))
            seeds.append((lx + dx, ly + CB_BOT_DY, 'down'))
        print(f"  {lb['text']}: 6 seeds")
    return seeds


# =============================================================================
# Visualization
# =============================================================================

def visualize(image_path, results, output_path):
    """Blue=wires, Red circles=dot junctions, Yellow=corners."""
    img = cv2.imread(image_path)
    if img is None:
        return
    vis = img.copy()

    # Wire segments
    for seg in results['segments']:
        pts = seg['path']
        for i in range(len(pts) - 1):
            cv2.line(vis, pts[i], pts[i + 1], (255, 100, 0), 2)

    # Dot junctions
    for j in results['junctions']:
        cv2.circle(vis, (j['x'], j['y']), CIRCLE_RADIUS, (0, 0, 255), 2)
        for d in j['paths']:
            ex = j['x'] + DIR_DX[d] * 25
            ey = j['y'] + DIR_DY[d] * 25
            cv2.arrowedLine(vis, (j['x'], j['y']), (ex, ey), (0, 255, 0), 2)

    # Corners
    for cx, cy in results['corners']:
        cv2.circle(vis, (cx, cy), 5, (0, 255, 255), -1)

    # Stats
    font = cv2.FONT_HERSHEY_SIMPLEX
    lines = [
        f"Segments: {len(results['segments'])}",
        f"Junctions: {len(results['junctions'])}",
        f"Corners: {len(results['corners'])}",
        f"Discarded boundary: {results['discarded']}",
    ]
    for i, text in enumerate(lines):
        y = 30 + i * 25
        cv2.putText(vis, text, (10, y), font, 0.6, (0, 0, 0), 2)
        cv2.putText(vis, text, (10, y), font, 0.6, (255, 255, 255), 1)

    cv2.imwrite(output_path, vis)
    print(f"Saved: {output_path}")


# =============================================================================
# Main
# =============================================================================

def main():
    parser = argparse.ArgumentParser(description='Crosshair Wire Tracer')
    parser.add_argument('--image', required=True, help='500 DPI schematic image')
    parser.add_argument('--text-csv', required=True, help='Text CSV for CB labels')
    parser.add_argument('--output', required=True, help='Output JSON')
    parser.add_argument('--threshold', type=int, default=140)
    parser.add_argument('--visualize', action='store_true')
    args = parser.parse_args()

    print("Crosshair Wire Tracer")
    print(f"  Circle: {CIRCLE_DIAMETER}px dia, Tips: {TIP_LENGTH}px")
    print(f"  Dot threshold: {DOT_FILL_THRESHOLD * 100:.0f}%")
    print(f"  Boundary filter: <{DEAD_END_MAX_PX}px dead-end = discard")
    print("=" * 60)

    # Load
    img = cv2.imread(args.image)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    H, W = gray.shape
    _, binary = cv2.threshold(gray, args.threshold, 255, cv2.THRESH_BINARY_INV)
    print(f"\nImage: {W}x{H}")

    # Crosshair
    ch = Crosshair()
    print(f"Circle pixels: {ch.pixel_count}")

    # Seeds
    cb_labels = find_labels(args.text_csv, '-CB')
    seeds = cb_seeds(cb_labels)
    print(f"Seeds: {len(seeds)}")

    # Trace
    print(f"\nTracing...")
    traced = set()
    results = {
        'segments': [],
        'junctions': [],
        'corners': [],
        'discarded': 0,
    }

    for sx, sy, sdir in seeds:
        if 0 <= sx < W and 0 <= sy < H:
            cx, cy = find_center(binary, sx, sy, ORIENT[sdir])
            trace(binary, cx, cy, sdir, ch, traced, results)

    total_pts = sum(len(s['path']) for s in results['segments'])
    print(f"\n  Segments: {len(results['segments'])}")
    print(f"  Junctions: {len(results['junctions'])}")
    print(f"  Corners: {len(results['corners'])}")
    print(f"  Discarded boundary paths: {results['discarded']}")
    print(f"  Total points: {total_pts}")

    # Save
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)

    save_data = {
        'template': {
            'circle_dia': CIRCLE_DIAMETER,
            'tip_len': TIP_LENGTH,
            'dot_threshold': DOT_FILL_THRESHOLD,
            'boundary_filter_px': DEAD_END_MAX_PX,
        },
        'seeds': len(seeds),
        'segments': len(results['segments']),
        'junctions': results['junctions'],
        'corners': [{'x': c[0], 'y': c[1]} for c in results['corners']],
        'discarded_boundary_paths': results['discarded'],
    }
    with open(out, 'w') as f:
        json.dump(save_data, f, indent=2)
    print(f"\nSaved: {out}")

    if args.visualize:
        vis_path = str(out).replace('.json', '.png')
        visualize(args.image, results, vis_path)


if __name__ == '__main__':
    main()
