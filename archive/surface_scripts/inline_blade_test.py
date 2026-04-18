#!/usr/bin/env python3
"""
Duplicate of the inline test that successfully detected 1 blade event
on L1_top S3 without false positives.

This is a simple walk tester — walks a single segment and checks
for the blade signature. It does NOT run the full trace pipeline
(no corners, no dots, no forward commit). Just walks a pre-known
path end-to-end and detects bumps + drift.

Useful for validating the blade detector on specific known segments
without interactions from other pipeline logic.
"""
import cv2
import numpy as np
from crosshair_tracer import Crosshair, DIR_DX, DIR_DY, PERPS, ORIENT


# Parameters — same as inline test that worked
BUMP_THRESHOLD_RATIO = 2.0
DRIFT_WINDOW = 30
DRIFT_MIN = 3
MIN_BUMP_LEN = 5


def measure_center_and_width(binary, x, y, orient, scan=20):
    """Return dark pixel center and width at (x,y). Matches inline test."""
    H, W = binary.shape
    if orient == 'V':
        lo = max(0, x - scan)
        hi = min(W, x + scan + 1)
        row = binary[y, lo:hi]
        if np.any(row > 0):
            dark = np.where(row > 0)[0]
            center = lo + int(np.mean(dark))
            first = lo + dark[0]
            last = lo + dark[-1]
            return center, last - first + 1
    else:
        lo = max(0, y - scan)
        hi = min(H, y + scan + 1)
        col = binary[lo:hi, x]
        if np.any(col > 0):
            dark = np.where(col > 0)[0]
            center = lo + int(np.mean(dark))
            first = lo + dark[0]
            last = lo + dark[-1]
            return center, last - first + 1
    return None, 0


def walk_segment(binary, ch, start_x, start_y, direction, end_x, end_y, label):
    """Walk a single segment from start to end, logging bumps and blades.
    Exact copy of the inline test logic."""
    H, W = binary.shape
    print(f'=== {label}: ({start_x},{start_y}) {direction} to ({end_x},{end_y}) ===')

    orient = ORIENT[direction]
    dx_s = DIR_DX[direction]
    dy_s = DIR_DY[direction]

    x, y = start_x, start_y
    baseline = 6
    width_samples = []

    in_bump = False
    bump_start_step = 0
    bump_arms_silent = True

    drift_watch = False
    drift_watch_start_step = 0
    drift_start_center = 0

    blade_events = []
    label_events = []

    step = 0
    while True:
        # End condition
        if orient == 'V':
            if direction == 'up' and y <= end_y:
                break
            if direction == 'down' and y >= end_y:
                break
        else:
            if direction == 'left' and x <= end_x:
                break
            if direction == 'right' and x >= end_x:
                break
        if not (0 <= x < W and 0 <= y < H):
            break

        center, width = measure_center_and_width(binary, x, y, orient)
        if center is None:
            step += 1
            x += dx_s
            y += dy_s
            continue

        left_arm = ch.tip(binary, x, y, PERPS[direction][0])
        right_arm = ch.tip(binary, x, y, PERPS[direction][1])
        fwd = ch.tip(binary, x, y, direction)

        # Baseline update (clean wire)
        if not in_bump and width <= 8 and left_arm == 0 and right_arm == 0 and fwd >= 0.8:
            width_samples.append(width)
            if len(width_samples) > 30:
                width_samples.pop(0)
            if len(width_samples) >= 10:
                baseline = int(np.median(width_samples))

        threshold = max(12, int(baseline * BUMP_THRESHOLD_RATIO))

        # === BUMP DETECTION ===
        if not in_bump and width >= threshold:
            in_bump = True
            bump_start_step = step
            bump_arms_silent = True
        elif in_bump:
            if left_arm >= 0.4 or right_arm >= 0.4:
                bump_arms_silent = False
            if width < threshold:
                bump_len = step - bump_start_step
                if bump_len >= MIN_BUMP_LEN and bump_arms_silent:
                    # Start drift watch
                    drift_watch = True
                    drift_watch_start_step = step
                    drift_start_center = center
                in_bump = False

        # === DRIFT WATCH (phase 2 of blade detection) ===
        if drift_watch:
            elapsed = step - drift_watch_start_step

            # Arms firing cancels (corner, not blade)
            if left_arm >= 0.4 or right_arm >= 0.4:
                drift_watch = False
            else:
                drift = abs(center - drift_start_center)
                if drift >= DRIFT_MIN:
                    blade_events.append({
                        'step': step,
                        'pos': (x, y),
                        'center': center,
                        'drift': drift,
                        'elapsed': elapsed,
                    })
                    drift_watch = False
                elif elapsed >= DRIFT_WINDOW:
                    drift_watch = False

        step += 1
        x += dx_s
        y += dy_s

    print(f'  Blade events: {len(blade_events)}')
    for e in blade_events:
        print(f'    step {e["step"]} pos={e["pos"]} '
              f'center_drift={e["drift"]}px elapsed={e["elapsed"]}')
    print()
    return blade_events


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('--image', default='extraction_results/10_sheet_101_500dpi.png')
    args = ap.parse_args()

    img = cv2.imread(args.image)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    _, binary = cv2.threshold(gray, 140, 255, cv2.THRESH_BINARY_INV)
    ch = Crosshair()

    # L1_top's 3 segments — known from previous traces
    walk_segment(binary, ch, 2729, 856, 'up', 2730, 627, 'L1_top S1 up')
    walk_segment(binary, ch, 2729, 640, 'left', 910, 640, 'L1_top S2 left')
    walk_segment(binary, ch, 923, 641, 'down', 923, 2676, 'L1_top S3 down')


if __name__ == '__main__':
    main()
