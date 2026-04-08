#!/usr/bin/env python3
"""
Rectangle Detection Pipeline for Schematic Housings/Cabinets

Pipeline:
1. Load original image (WITH text, 500 DPI) for wire detection
2. From CB labels, use 3-pole template to find 6 wire seed points
3. Trace each wire from seed: follow dark pixels, at dead ends check
   perpendicular for 90-degree corners
4. Post-filter: remove dashed/dotted paths
5. Mask solid wire paths from text-masked image
6. Detect rectangles (housing/cabinet boundaries)

CB 3-pole template (500 DPI offsets from -CB label):
  Wire DX: +195, +260, +327 (L1, L2, L3)
  Top entry DY: -45
  Bottom exit DY: +175

Usage:
  python3 detect_rectangles.py \
    --original extraction_results/10_sheet_101_500dpi.png \
    --no-text extraction_results/10_sheet_101_500dpi_no_text.png \
    --text-csv extraction_results/10_sheet_101_text_500dpi.csv \
    --output extraction_results/10_sheet_101_500dpi_boundaries.json \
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
# Pixel tracing with corner detection
# =============================================================================

def is_dot(binary, x, y, orient, W, H, scan=15, dot_size=25):
    """Check if there's a verified dot (filled circle >= dot_size px) at (x,y).
    A dot is a localized wide dark area — wide at center, narrow 15px away."""
    if orient == 'V':
        # Measure width at this point
        lo, hi = max(0, x - scan), min(W, x + scan + 1)
        row = binary[y, lo:hi]
        if not np.any(row > 0):
            return False
        dc = np.where(row > 0)[0]
        width_here = dc[-1] - dc[0] + 1
        if width_here < dot_size:
            return False
        # Check 15px above and below — should be narrow (just wire, not wall)
        for check_y in [y - 15, y + 15]:
            if 0 <= check_y < H:
                crow = binary[check_y, lo:hi]
                if np.any(crow > 0):
                    cd = np.where(crow > 0)[0]
                    if cd[-1] - cd[0] + 1 >= dot_size:
                        return False  # still wide = wall, not dot
        return True
    else:
        lo, hi = max(0, y - scan), min(H, y + scan + 1)
        col = binary[lo:hi, x]
        if not np.any(col > 0):
            return False
        dr = np.where(col > 0)[0]
        height_here = dr[-1] - dr[0] + 1
        if height_here < dot_size:
            return False
        for check_x in [x - 15, x + 15]:
            if 0 <= check_x < W:
                ccol = binary[lo:hi, check_x]
                if np.any(ccol > 0):
                    cd = np.where(ccol > 0)[0]
                    if cd[-1] - cd[0] + 1 >= dot_size:
                        return False
        return True


def is_t_junction(binary, x, y, dx, dy, orient, W, H,
                  t_scan=5, min_path_len=15, look_ahead=20, ahead_scan=10):
    """Check if current position is a T-junction (no dot).
    A T-junction means:
    1. Both perpendicular directions have dark paths extending at least
       min_path_len pixels (not just a thin wire crossing)
    2. Wire does NOT continue straight ahead past this point
    3. No dot present (caller checks dot first)
    Returns True if this is a T where the tracer should stop."""

    def perp_path_length(start_d, direction, max_check=60):
        """Count how far dark pixels extend in a perpendicular direction."""
        count = 0
        for d in range(start_d, max_check + 1):
            if orient == 'V':
                tx = x + d * direction
                if 0 <= tx < W:
                    lo, hi = max(0, y - t_scan), min(H, y + t_scan + 1)
                    if np.any(binary[lo:hi, tx] > 0):
                        count += 1
                    else:
                        break
                else:
                    break
            else:
                ty = y + d * direction
                if 0 <= ty < H:
                    lo, hi = max(0, x - t_scan), min(W, x + t_scan + 1)
                    if np.any(binary[ty, lo:hi] > 0):
                        count += 1
                    else:
                        break
                else:
                    break
        return count

    # Check both perpendicular directions extend at least min_path_len
    len_neg = perp_path_length(3, -1)
    len_pos = perp_path_length(3, 1)

    if len_neg < min_path_len or len_pos < min_path_len:
        return False  # Not a T — one or both directions too short

    # Both directions have substantial paths. Check if wire continues ahead.
    for d in range(8, look_ahead + 1):
        ax = x + d * dx
        ay = y + d * dy
        if 0 <= ax < W and 0 <= ay < H:
            if dy != 0:
                lo, hi = max(0, ax - ahead_scan), min(W, ax + ahead_scan + 1)
                if np.any(binary[ay, lo:hi] > 0):
                    return False  # Continues ahead — crossing, not T
            else:
                lo, hi = max(0, ay - ahead_scan), min(H, ay + ahead_scan + 1)
                if np.any(binary[lo:hi, ax] > 0):
                    return False

    return True  # Both perpendicular paths long, no continuation = T → stop


def trace_one_dir(binary, x, y, dx, dy, W, H, max_gap=8, scan=10):
    """Trace a wire in one direction.
    Rules:
    - Dot along path → T-junction, branch both directions
    - Hit a boundary wall (dark extends far both perp dirs) → stop (T)
    - Dead end, 1 perpendicular direction → corner, follow
    - Dead end, 2 perpendicular directions without dot → stop (T)
    Returns (path, last_good_x, last_good_y, corners_found)."""
    path = []
    gap = 0
    last_good_x, last_good_y = x, y
    corners_found = []
    orient = 'V' if dy != 0 else 'H'

    while 0 <= x < W and 0 <= y < H:
        if dy != 0:  # vertical
            lo, hi = max(0, x - scan), min(W, x + scan + 1)
            row = binary[y, lo:hi]
            if np.any(row > 0):
                dark_cols = np.where(row > 0)[0]
                x = lo + int(np.mean(dark_cols))
                last_good_x, last_good_y = x, y
                gap = 0

                # Dot first — if dot, branch
                if is_dot(binary, x, y, 'V', W, H):
                    perps = check_perpendicular(binary, x, y, 'V', W, H)
                    corners_found.extend(perps)
                # No dot — check if T-junction (both perp dirs, no ahead) → stop
                elif is_t_junction(binary, x, y, dx, dy, 'V', W, H):
                    return path, last_good_x, last_good_y, corners_found
            else:
                gap += 1
                if gap > max_gap:
                    perps = check_perpendicular(binary, last_good_x, last_good_y,
                                                'V', W, H)
                    if len(perps) == 1:
                        corners_found.extend(perps)
                    return path, last_good_x, last_good_y, corners_found
        else:  # horizontal
            lo, hi = max(0, y - scan), min(H, y + scan + 1)
            col = binary[lo:hi, x]
            if np.any(col > 0):
                dark_rows = np.where(col > 0)[0]
                y = lo + int(np.mean(dark_rows))
                last_good_x, last_good_y = x, y
                gap = 0

                if is_dot(binary, x, y, 'H', W, H):
                    perps = check_perpendicular(binary, x, y, 'H', W, H)
                    corners_found.extend(perps)
                elif is_t_junction(binary, x, y, dx, dy, 'H', W, H):
                    return path, last_good_x, last_good_y, corners_found
            else:
                gap += 1
                if gap > max_gap:
                    perps = check_perpendicular(binary, last_good_x, last_good_y,
                                                'H', W, H)
                    if len(perps) == 1:
                        corners_found.extend(perps)
                    return path, last_good_x, last_good_y, corners_found

        path.append((x, y))
        x += dx
        y += dy

    return path, last_good_x, last_good_y, corners_found


def check_perpendicular(binary, x, y, from_orient, W, H, scan=15, search_dist=60):
    """Check perpendicular directions for wire continuation.
    Returns list of (cx, cy, new_orient) — 0, 1, or 2 directions found."""
    found = []
    if from_orient == 'V':
        for direction in [-1, 1]:
            for d in range(3, search_dist + 1):
                tx = x + d * direction
                if 0 <= tx < W:
                    lo, hi = max(0, y - scan), min(H, y + scan + 1)
                    if np.any(binary[lo:hi, tx] > 0):
                        found.append((tx, y, 'H'))
                        break
    else:
        for direction in [-1, 1]:
            for d in range(3, search_dist + 1):
                ty = y + d * direction
                if 0 <= ty < H:
                    lo, hi = max(0, x - scan), min(W, x + scan + 1)
                    if np.any(binary[ty, lo:hi] > 0):
                        found.append((x, ty, 'V'))
                        break
    return found


def trace_wire_full(binary, start_x, start_y, orient, W, H,
                    traced_set, max_depth=10):
    """Trace a wire from a starting point in both directions.
    Corners are detected as soon as dark pixels end in current direction.
    Returns list of (orient, path) tuples for all segments."""

    all_segments = []
    queue = [(start_x, start_y, orient, 0)]

    while queue:
        x, y, cur_orient, depth = queue.pop(0)
        if depth > max_depth:
            continue

        key = (x // 20, y // 20, cur_orient)
        if key in traced_set:
            continue
        traced_set.add(key)

        if cur_orient == 'V':
            dirs = [(0, -1), (0, 1)]
        else:
            dirs = [(-1, 0), (1, 0)]

        full_path = [(x, y)]

        for ddx, ddy in dirs:
            path, end_x, end_y, corners = trace_one_dir(
                binary, x + ddx, y + ddy, ddx, ddy, W, H
            )
            full_path.extend(path)

            # Queue up any corners found during tracing
            for cx, cy, new_orient in corners:
                if depth < max_depth:
                    queue.append((cx, cy, new_orient, depth + 1))

        if len(full_path) >= 10:
            all_segments.append((cur_orient, full_path))

    return all_segments


# =============================================================================
# CB template and seed generation
# =============================================================================

# 3-pole CB template at 500 DPI: offsets from -CB label position
CB_WIRE_DX = [195, 260, 327]  # L1, L2, L3
CB_TOP_DY = -45
CB_BOT_DY = 175


def find_cb_seeds(cb_labels):
    """Generate 6 seed points per CB label using the 3-pole template."""
    seeds = []
    for label in cb_labels:
        lx, ly = label['x'], label['y']
        for dx in CB_WIRE_DX:
            seeds.append((lx + dx, ly + CB_TOP_DY, 'V'))
            seeds.append((lx + dx, ly + CB_BOT_DY, 'V'))
        print(f"  {label['text']}: 6 seeds at x={[lx+dx for dx in CB_WIRE_DX]}")
    return seeds


# =============================================================================
# Dashed filter
# =============================================================================

def is_dashed(gray, path, orient, W, H, scan=7, min_gaps=8, max_gap_size=50):
    """Check if a path is dashed. Dashed = many small regular gaps."""
    if len(path) < 75:
        return False

    pixels = []
    for px, py in path:
        if orient == 'V':
            lo, hi = max(0, px - scan), min(W, px + scan + 1)
            dark = bool(np.any(gray[py, lo:hi] < 140)) if 0 <= py < H else False
        else:
            lo, hi = max(0, py - scan), min(H, py + scan + 1)
            dark = bool(np.any(gray[lo:hi, px] < 140)) if 0 <= px < W else False
        pixels.append(dark)

    gaps = []
    gl = 0
    for d in pixels:
        if not d:
            gl += 1
        else:
            if gl > 0:
                gaps.append(gl)
            gl = 0

    small = [g for g in gaps if g <= max_gap_size]
    return len(small) >= min_gaps


# =============================================================================
# Rectangle detection
# =============================================================================

def detect_boundary_rectangles(no_text_gray, wire_mask,
                               min_area=500, h_kernel=100, v_kernel=100):
    """Detect rectangular boundaries with wire mask applied."""
    H, W = no_text_gray.shape
    _, binary = cv2.threshold(no_text_gray, 128, 255, cv2.THRESH_BINARY_INV)
    cleaned = cv2.bitwise_and(binary, cv2.bitwise_not(wire_mask))

    hk = cv2.getStructuringElement(cv2.MORPH_RECT, (h_kernel, 1))
    vk = cv2.getStructuringElement(cv2.MORPH_RECT, (1, v_kernel))
    h_lines = cv2.morphologyEx(cleaned, cv2.MORPH_OPEN, hk)
    v_lines = cv2.morphologyEx(cleaned, cv2.MORPH_OPEN, vk)
    combined = cv2.bitwise_or(h_lines, v_lines)

    contours, _ = cv2.findContours(combined, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)

    rectangles = []
    for cnt in contours:
        area = cv2.contourArea(cnt)
        if area < min_area:
            continue
        x, y, w, h = cv2.boundingRect(cnt)
        if w * h == 0:
            continue
        ratio = area / (w * h)
        if ratio < 0.3:
            continue
        aspect = min(w, h) / max(w, h) if max(w, h) > 0 else 0
        if aspect < 0.05:
            continue
        if w > W * 0.9 or h > H * 0.9:
            continue
        rectangles.append({
            'x': int(x), 'y': int(y), 'w': int(w), 'h': int(h),
            'area': int(area), 'rect_ratio': round(ratio, 3),
            'aspect': round(aspect, 3)
        })

    rectangles.sort(key=lambda r: r['area'], reverse=True)
    return rectangles


# =============================================================================
# Visualization
# =============================================================================

def visualize(original_path, all_segments, output_path):
    """Blue overlay = traced wires."""
    img = cv2.imread(original_path)
    if img is None:
        return
    vis = img.copy()
    H, W = vis.shape[:2]

    mask = np.zeros((H, W), dtype=np.uint8)
    for orient, path in all_segments:
        for px, py in path:
            cv2.circle(mask, (px, py), 3, 255, -1)

    overlay = np.zeros_like(img)
    overlay[:, :, 0] = mask
    vis = cv2.addWeighted(vis, 1.0, overlay, 2.0, 0)

    cv2.imwrite(output_path, vis)
    print(f"Saved: {output_path}")


# =============================================================================
# Helpers
# =============================================================================

def find_labels(csv_path, prefix):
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
                    'w': int(row['width']),
                    'h': int(row['height']),
                })
    return labels


# =============================================================================
# Main
# =============================================================================

def main():
    parser = argparse.ArgumentParser(
        description='Detect rectangular boundaries after tracing CB wires'
    )
    parser.add_argument('--original', required=True)
    parser.add_argument('--no-text', required=True)
    parser.add_argument('--text-csv', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--wire-thickness', type=int, default=8)
    parser.add_argument('--visualize', action='store_true')

    args = parser.parse_args()

    print("Rectangle Detection Pipeline (500 DPI, CB template seeds)")
    print("=" * 60)

    # 1. Load
    print(f"\n1. Loading images")
    original = cv2.imread(args.original)
    original_gray = cv2.cvtColor(original, cv2.COLOR_BGR2GRAY)
    no_text_gray = cv2.imread(args.no_text, cv2.IMREAD_GRAYSCALE)
    H, W = original_gray.shape
    print(f"   Size: {W}x{H}")

    _, binary = cv2.threshold(original_gray, 140, 255, cv2.THRESH_BINARY_INV)

    # 2. CB seeds from template
    print(f"\n2. CB wire seeds (3-pole template)")
    cb_labels = find_labels(args.text_csv, '-CB')
    seeds = find_cb_seeds(cb_labels)
    print(f"   Total seeds: {len(seeds)}")

    # 3. Trace wires with corner detection
    print(f"\n3. Tracing wires (with 90-degree corner detection)")
    traced_set = set()
    all_segments = []
    for sx, sy, orient in seeds:
        segs = trace_wire_full(binary, sx, sy, orient, W, H, traced_set)
        all_segments.extend(segs)
    print(f"   Segments traced: {len(all_segments)}")

    # 4. Filter dashed
    print(f"\n4. Filtering dashed/dotted paths")
    solid = []
    dashed = []
    for orient, path in all_segments:
        if is_dashed(original_gray, path, orient, W, H):
            dashed.append((orient, path))
        else:
            solid.append((orient, path))
    print(f"   Solid (kept): {len(solid)}")
    print(f"   Dashed (removed): {len(dashed)}")

    # 5. Wire mask
    print(f"\n5. Building wire mask")
    wire_mask = np.zeros((H, W), dtype=np.uint8)
    for orient, path in solid:
        for px, py in path:
            cv2.circle(wire_mask, (px, py), args.wire_thickness // 2, 255, -1)
    print(f"   Wire pixels: {np.sum(wire_mask > 0)}")

    # 6. Detect rectangles
    print(f"\n6. Detecting boundary rectangles")
    rectangles = detect_boundary_rectangles(no_text_gray, wire_mask)
    print(f"   Found {len(rectangles)} rectangles")
    for rect in rectangles[:15]:
        print(f"     {rect['w']}x{rect['h']} at ({rect['x']},{rect['y']}) ratio={rect['rect_ratio']}")

    # 7. Save
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    result = {
        'dpi': 500,
        'total_segments': len(all_segments),
        'solid_wires': len(solid),
        'dashed_filtered': len(dashed),
        'total_rectangles': len(rectangles),
        'rectangles': rectangles,
    }
    with open(output_path, 'w') as f:
        json.dump(result, f, indent=2)
    print(f"\n   Saved: {output_path}")

    # 8. Visualize — just blue wires
    if args.visualize:
        vis_path = str(output_path).replace('.json', '.png')
        print(f"\n7. Visualization (blue = wires only)")
        visualize(args.original, solid, vis_path)


if __name__ == '__main__':
    main()
