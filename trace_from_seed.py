#!/usr/bin/env python3
"""
Wire tracer with slope-lock, dot/label/blade detection.

Standalone script that imports Crosshair from crosshair_tracer but
runs its own trace function with all the rules we've been developing:

1. Slope lock — calculate wire slope from first 20 steps, march along it
2. Dot junctions — 20px dot >= 97% + 26px quadrant >= 25%
3. Cable labels — short symmetric width bump, not both arms
4. Switch blades — width bump with no arms + post-bump dark-center drift
5. Forward commit — 5 dead steps → circle-guided mode
6. Corners — at circle<5%, single arm fired + 100px probe = turn
7. T-termination — both arms fired = wire ends

Usage:
    python3 trace_from_seed.py --seed L1_top
    python3 trace_from_seed.py --x 2728 --y 856 --dir up --label test1
"""
import cv2
import numpy as np
import argparse
from pathlib import Path

from crosshair_tracer import (
    Crosshair, find_center, probe_path,
    CIRCLE_RADIUS, DOT_RADIUS, TIP_LENGTH,
    DIR_DX, DIR_DY, PERPS, ORIENT, OPPOSITE,
    DOT_FILL_THRESHOLD, FWD_COMMIT_STEPS,
)

# Cable label rules
LABEL_MIN_STEPS = 3
LABEL_MAX_STEPS = 10
LABEL_MIN_WIDTH_RATIO = 2.0
LABEL_SYM_TOLERANCE = 3

# Switch blade rules (phase 1: bump with no arms; phase 2: dark-center drifts)
BLADE_BUMP_MIN = 5
BLADE_DRIFT_WINDOW = 30
BLADE_DRIFT_MIN = 3


def measure_bump_and_center(binary, x, y, orient, scan=30):
    """Return (width, left_ext, right_ext, dark_center)."""
    H, W = binary.shape
    if orient == 'V':
        lo = max(0, x - scan)
        hi = min(W, x + scan + 1)
        row = binary[y, lo:hi]
        if np.any(row > 0):
            dark = np.where(row > 0)[0]
            first = dark[0] + lo
            last = dark[-1] + lo
            center = lo + int(np.mean(dark))
            return last - first + 1, x - first, last - x, center
    else:
        lo = max(0, y - scan)
        hi = min(H, y + scan + 1)
        col = binary[lo:hi, x]
        if np.any(col > 0):
            dark = np.where(col > 0)[0]
            first = dark[0] + lo
            last = dark[-1] + lo
            center = lo + int(np.mean(dark))
            return last - first + 1, y - first, last - y, center
    return 0, 0, 0, None


def trace_slope(binary, start_x, start_y, direction, ch, label=''):
    """
    Slope-locked wire tracer with full rule set.
    Returns (paths, events, branches).
    """
    H, W = binary.shape
    x, y = float(start_x), float(start_y)
    orient = ORIENT[direction]
    dx_s, dy_s = DIR_DX[direction], DIR_DY[direction]

    # Phase 1: first 20 steps → calculate wire slope
    centers = []
    ix, iy = int(x), int(y)
    for _ in range(20):
        scan = 5
        if orient == 'V':
            lo, hi = max(0, ix - scan), min(W, ix + scan + 1)
            row = binary[iy, lo:hi]
            if np.any(row > 0):
                dark = np.where(row > 0)[0]
                cx = lo + float(np.mean(dark))
                centers.append((cx, float(iy)))
                ix = int(cx)
        else:
            lo, hi = max(0, iy - scan), min(H, iy + scan + 1)
            col = binary[lo:hi, ix]
            if np.any(col > 0):
                dark = np.where(col > 0)[0]
                cy = lo + float(np.mean(dark))
                centers.append((float(ix), cy))
                iy = int(cy)
        ix += dx_s
        iy += dy_s

    if len(centers) >= 10:
        if orient == 'V':
            slope = (centers[-1][0] - centers[0][0]) / len(centers)
        else:
            slope = (centers[-1][1] - centers[0][1]) / len(centers)
    else:
        slope = 0.0

    x = centers[0][0] if centers else float(start_x)
    y = centers[0][1] if centers else float(start_y)

    all_paths = [[(int(x), int(y))]]
    events = []
    branches = []

    # Trace state
    fwd_dead_count = 0
    committed = False
    max_left = max_right = 0.0
    drift_positions = []
    in_dot = False
    dot_arms_seen = set()
    clean_steps = 0
    width_baseline = 6
    width_samples = []

    # Bump state
    in_bump = False
    bump_start_step = 0
    bump_start_xy = (0, 0)
    bump_was_asymmetric = False
    bump_both_arms = False
    bump_any_arm = False

    # Blade drift watch
    drift_watch = False
    drift_start_step = 0
    drift_start_center = 0

    for step in range(50000):
        ix, iy = int(round(x)), int(round(y))
        if not (0 <= ix < W and 0 <= iy < H):
            events.append({'type': 'boundary', 'step': step})
            break

        dot_val = ch.dot_fill(binary, ix, iy)
        circle = ch.circle_fill(binary, ix, iy)
        fwd = ch.tip(binary, ix, iy, direction)
        p1, p2 = PERPS[direction]
        left_arm = ch.tip(binary, ix, iy, p1)
        right_arm = ch.tip(binary, ix, iy, p2)
        all_paths[-1].append((ix, iy))

        width, le, re, dark_center = measure_bump_and_center(binary, ix, iy, orient)

        # Baseline update — clean wire only
        if (not in_bump and not committed and 0 < width <= 8
                and left_arm == 0 and right_arm == 0 and fwd >= 0.8):
            width_samples.append(width)
            if len(width_samples) > 30:
                width_samples.pop(0)
            if len(width_samples) >= 10:
                width_baseline = int(np.median(width_samples))

        threshold = max(12, int(width_baseline * LABEL_MIN_WIDTH_RATIO))

        # === BLADE DRIFT WATCH (phase 2) ===
        if drift_watch:
            elapsed = step - drift_start_step
            if left_arm >= 0.4 or right_arm >= 0.4:
                drift_watch = False  # corner/crossing, not a blade
            elif dark_center is not None:
                drift = abs(dark_center - drift_start_center)
                if drift >= BLADE_DRIFT_MIN:
                    events.append({
                        'type': 'blade',
                        'x': ix, 'y': iy,
                        'drift': drift,
                        'elapsed': elapsed,
                        'step': step,
                    })
                    break
                elif elapsed >= BLADE_DRIFT_WINDOW:
                    drift_watch = False

        # === WIDTH BUMP DETECTION ===
        if not in_dot and not committed:
            if not in_bump and width >= threshold:
                in_bump = True
                bump_start_step = step
                bump_start_xy = (ix, iy)
                bump_was_asymmetric = abs(le - re) > LABEL_SYM_TOLERANCE
                bump_both_arms = (left_arm >= 0.4 and right_arm >= 0.4)
                bump_any_arm = (left_arm >= 0.4 or right_arm >= 0.4)
            elif in_bump:
                if width >= threshold:
                    if abs(le - re) > LABEL_SYM_TOLERANCE:
                        bump_was_asymmetric = True
                    if left_arm >= 0.4 and right_arm >= 0.4:
                        bump_both_arms = True
                    if left_arm >= 0.4 or right_arm >= 0.4:
                        bump_any_arm = True
                else:
                    bump_len = step - bump_start_step
                    # Label check
                    if (LABEL_MIN_STEPS <= bump_len <= LABEL_MAX_STEPS
                            and not bump_was_asymmetric
                            and not bump_both_arms):
                        events.append({
                            'type': 'label',
                            'x': bump_start_xy[0], 'y': bump_start_xy[1],
                            'len': bump_len, 'step': step,
                        })
                    # Blade phase 2 eligibility
                    if bump_len >= BLADE_BUMP_MIN and not bump_any_arm:
                        drift_watch = True
                        drift_start_step = step
                        drift_start_center = dark_center if dark_center is not None else ix
                    in_bump = False

        # Slope nudge on clean wire
        if (fwd >= 0.4 and left_arm == 0 and right_arm == 0
                and not in_dot and not committed and not in_bump):
            clean_steps += 1
            if clean_steps % 50 == 0:
                scan = 5
                if orient == 'V':
                    lo, hi = max(0, ix - scan), min(W, ix + scan + 1)
                    row = binary[iy, lo:hi]
                    if np.any(row > 0):
                        dark = np.where(row > 0)[0]
                        drift = lo + float(np.mean(dark)) - x
                        slope += drift * 0.002
                        x += drift * 0.1
                else:
                    lo, hi = max(0, iy - scan), min(H, iy + scan + 1)
                    col = binary[lo:hi, ix]
                    if np.any(col > 0):
                        dark = np.where(col > 0)[0]
                        drift = lo + float(np.mean(dark)) - y
                        slope += drift * 0.002
                        y += drift * 0.1
        else:
            clean_steps = 0

        # === DOT JUNCTION ===
        if dot_val >= DOT_FILL_THRESHOLD and ch.is_real_dot(binary, ix, iy):
            if not in_dot:
                in_dot = True
                dot_arms_seen = set()
                events.append({'type': 'dot', 'x': ix, 'y': iy, 'step': step})
                in_bump = False
                drift_watch = False
            came_from = OPPOSITE[direction]
            for arm_dir, arm_val in [(p1, left_arm), (p2, right_arm)]:
                if arm_dir == came_from:
                    continue
                if arm_val >= 0.4 and arm_dir not in dot_arms_seen:
                    dot_arms_seen.add(arm_dir)
                    bdx, bdy = DIR_DX[arm_dir], DIR_DY[arm_dir]
                    bx = ix + bdx * (DOT_RADIUS + 1)
                    by = iy + bdy * (DOT_RADIUS + 1)
                    if 0 <= bx < W and 0 <= by < H:
                        bcx, bcy = find_center(binary, bx, by, ORIENT[arm_dir])
                        branches.append({
                            'x': bcx, 'y': bcy, 'dir': arm_dir,
                            'label': f'{label}->{arm_dir}',
                        })
                        events.append({'type': 'branch', 'dir': arm_dir, 'step': step})
            x += slope; x += dx_s; y += dy_s
            continue
        else:
            in_dot = False

        # Forward commit
        if fwd < 0.4:
            fwd_dead_count += 1
            if fwd_dead_count >= FWD_COMMIT_STEPS and not committed:
                committed = True
                drift_positions = [(ix, iy)]
                max_left = max_right = 0.0
        else:
            if not committed:
                fwd_dead_count = 0

        if committed:
            max_left = max(max_left, left_arm)
            max_right = max(max_right, right_arm)
            drift_positions.append((ix, iy))
            if circle < 0.05:
                dx_drift = (abs(drift_positions[-1][0] - drift_positions[0][0])
                            if len(drift_positions) >= 5 else 0)
                hl = max_left >= 0.4
                hr = max_right >= 0.4
                if hl and hr:
                    events.append({'type': 'T_terminate', 'x': ix, 'y': iy, 'step': step})
                    break
                if hl or hr:
                    turn = p1 if max_left >= max_right else p2
                    tdx, tdy = DIR_DX[turn], DIR_DY[turn]
                    px0 = ix + tdx * (CIRCLE_RADIUS + 1)
                    py0 = iy + tdy * (CIRCLE_RADIUS + 1)
                    is_real, probe_dist = probe_path(binary, px0, py0, turn, max_dist=100)
                    if not is_real:
                        events.append({'type': 'stub_end', 'x': ix, 'y': iy, 'step': step})
                        break
                    events.append({'type': 'corner', 'x': ix, 'y': iy, 'turn': turn, 'step': step})
                    found = False
                    for d in range(1, 40):
                        sx2 = ix + tdx * d
                        sy2 = iy + tdy * d
                        if 0 <= sx2 < W and 0 <= sy2 < H:
                            fx, fy = find_center(binary, sx2, sy2, ORIENT[turn])
                            cf = ch.circle_fill(binary, fx, fy)
                            if cf > 0.15:
                                x, y = float(fx), float(fy)
                                direction = turn
                                orient = ORIENT[direction]
                                dx_s = DIR_DX[direction]
                                dy_s = DIR_DY[direction]
                                committed = False
                                fwd_dead_count = 0
                                max_left = max_right = 0.0
                                slope = 0.0
                                width_samples = []
                                in_bump = False
                                drift_watch = False
                                all_paths.append([(int(x), int(y))])
                                found = True
                                break
                    if not found:
                        events.append({'type': 'dead_end', 'x': ix, 'y': iy, 'step': step})
                        break
                    x += slope; x += dx_s; y += dy_s
                    continue
                elif dx_drift >= 3:
                    events.append({'type': 'diagonal', 'x': ix, 'y': iy, 'step': step})
                    break
                else:
                    events.append({'type': 'dead_end', 'x': ix, 'y': iy, 'step': step})
                    break

        x += slope
        x += dx_s
        y += dy_s

    return all_paths, events, branches


# =============================================================================
# CB seed template (true 500 DPI)
# =============================================================================

CB_LABEL_X = 2537
CB_LABEL_Y = 815
CB_WIRE_DX = [191, 257, 323]  # L1, L2, L3
CB_TOP_DY = 41
CB_BOT_DY = 130

CB_SEEDS = {
    'L1_top': (CB_LABEL_X + 191, CB_LABEL_Y + 41, 'up'),
    'L1_bot': (CB_LABEL_X + 191, CB_LABEL_Y + 130, 'down'),
    'L2_top': (CB_LABEL_X + 257, CB_LABEL_Y + 41, 'up'),
    'L2_bot': (CB_LABEL_X + 257, CB_LABEL_Y + 130, 'down'),
    'L3_top': (CB_LABEL_X + 323, CB_LABEL_Y + 41, 'up'),
    'L3_bot': (CB_LABEL_X + 323, CB_LABEL_Y + 130, 'down'),
}


def draw_trace(img, paths, events, branches=None, color=(255, 100, 0)):
    """Draw trace paths and event markers on image. Returns annotated image."""
    vis = img.copy()
    for seg in paths:
        for j in range(len(seg) - 1):
            cv2.line(vis, seg[j], seg[j + 1], color, 4)
    if paths:
        cv2.drawMarker(vis, paths[0][0], (0, 255, 255), cv2.MARKER_STAR, 20, 3)

    for ev in events:
        t = ev['type']
        if 'x' not in ev or 'y' not in ev:
            continue
        pos = (ev['x'], ev['y'])
        if t == 'dot':
            cv2.circle(vis, pos, DOT_RADIUS, (0, 0, 255), 3)
        elif t == 'corner':
            cv2.circle(vis, pos, 10, (0, 165, 255), -1)
        elif t == 'T_terminate':
            cv2.drawMarker(vis, pos, (0, 0, 255), cv2.MARKER_DIAMOND, 25, 3)
        elif t == 'stub_end':
            cv2.drawMarker(vis, pos, (0, 0, 255), cv2.MARKER_SQUARE, 25, 3)
        elif t == 'blade':
            cv2.drawMarker(vis, pos, (255, 0, 255), cv2.MARKER_STAR, 35, 4)
            cv2.putText(vis, 'BLADE', (pos[0] + 20, pos[1] + 5),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 0, 255), 2)
        elif t == 'label':
            cv2.circle(vis, pos, 12, (0, 255, 255), 3)
            cv2.putText(vis, 'LBL', (pos[0] + 15, pos[1] + 5),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 2)
        elif t == 'diagonal':
            cv2.drawMarker(vis, pos, (0, 0, 255), cv2.MARKER_TILTED_CROSS, 25, 3)
        elif t == 'dead_end':
            cv2.drawMarker(vis, pos, (0, 0, 255), cv2.MARKER_CROSS, 20, 3)

    if branches:
        for b in branches:
            cv2.circle(vis, (b['x'], b['y']), 8, (0, 255, 255), -1)
    return vis


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--image', default='extraction_results/10_sheet_101_500dpi.png')
    ap.add_argument('--seed', help='CB seed name (L1_top, L1_bot, L2_top, ...)')
    ap.add_argument('--x', type=int)
    ap.add_argument('--y', type=int)
    ap.add_argument('--dir', help='up/down/left/right')
    ap.add_argument('--label', default='trace')
    ap.add_argument('--output', default='extraction_results/{label}_trace.png')
    args = ap.parse_args()

    if args.seed:
        if args.seed not in CB_SEEDS:
            print(f'Unknown seed {args.seed}. Options: {list(CB_SEEDS.keys())}')
            return
        sx, sy, sdir = CB_SEEDS[args.seed]
        label = args.seed
    else:
        sx, sy, sdir = args.x, args.y, args.dir
        label = args.label

    img = cv2.imread(args.image)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    _, binary = cv2.threshold(gray, 140, 255, cv2.THRESH_BINARY_INV)
    ch = Crosshair()

    cx, cy = find_center(binary, sx, sy, ORIENT[sdir])
    paths, events, branches = trace_slope(binary, cx, cy, sdir, ch, label)

    print(f'=== {label} seed=({cx},{cy}) dir={sdir} ===')
    print(f'Segments: {len(paths)}  Stop: {events[-1]["type"] if events else "max"}')
    for i, seg in enumerate(paths):
        print(f'  S{i+1}: {seg[0]} -> {seg[-1]}  ({len(seg)} pts)')
    print(f'\nEvents ({len(events)}):')
    for ev in events:
        print(f'  {ev}')
    print(f'\nBranches: {len(branches)}')

    vis = draw_trace(img, paths, events, branches)
    out_path = args.output.format(label=label)
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(out_path, vis)

    # Also save to Finder-visible location
    finder_path = f'/Users/josephgorenflo/Documents/traceagentmain/extraction_results_500dpi/{label}_trace.png'
    Path(finder_path).parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(finder_path, vis)

    print(f'\nSaved:\n  {out_path}\n  {finder_path}')


if __name__ == '__main__':
    main()
