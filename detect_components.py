#!/usr/bin/env python3
"""
Rectangle detector for component bodies — runs on any cropped schematic sheet.

Pipeline:
  1. Threshold the cropped sheet.
  2. Mask text bounding boxes (paint white).
  3. Mask every traced wire pixel from trace_all_templates (paint white).
  4. Morphological close to stitch rectangle outlines.
  5. findContours + polygon approximation.
  6. Filter for 4-vertex, near-rectangular, size-reasonable shapes.
  7. Anchor each rectangle to nearest OCR label inside/near it.

Usage:
  python detect_components.py \\
    --image pipeline_500dpi/10_sheet_101.png \\
    --csv   pipeline_500dpi/10_sheet_101_paragraphs.csv \\
    --outdir extraction_sheet_101/

Output filenames are derived from the image stem: <stem>_rectangles.png,
<stem>_rectangles.json, <stem>_lines.png (debug visualization).
"""
import argparse
import sys
import json
from pathlib import Path

import cv2
import numpy as np

# Use the same trace/ module the tracer script uses.
HERE = Path(__file__).parent
sys.path.insert(0, str(HERE / 'trace'))

from crosshair_tracer import Crosshair, find_center, ORIENT  # noqa: E402
from trace_from_seed import trace_slope  # noqa: E402
from templates import (  # noqa: E402
    load_text_anchors, find_anchors, find_anchors_by_prefix,
    find_anchors_by_regex, find_anchors_by_any_regex,
    resolve_template, resolve_xref_template, resolve_terminal_template,
    resolve_pe_busbar_template, resolve_ct_template,
    resolve_pe_wire_label_template,
    find_shared_row_ys, _collect_terminal_like_anchors,
    CB_TEMPLATE, PB_TEMPLATE, XREF_TEMPLATE, TERMINAL_TEMPLATE,
    PE_TEMPLATE, PE_BUSBAR_TEMPLATE, CT_TEMPLATE, PE_WIRE_LABEL_TEMPLATE,
    _xref_seed_id, _terminal_seed_id, _pe_seed_id, _ct_seed_id,
    _pe_wire_seed_id,
)

# Masking thickness: how wide to paint each traced wire + text bbox padding.
WIRE_MASK_THICKNESS = 9
TEXT_MASK_PAD       = 3

# Hough line-segment parameters. Dashed outline = many short collinear
# segments; Hough collapses them via maxLineGap into long lines we can pair.
HOUGH_THRESHOLD = 30
HOUGH_MIN_LEN   = 20
HOUGH_MAX_GAP   = 40
# After Hough we merge near-collinear segments; lines below this total
# span are ignored.
MIN_LINE_LEN    = 60
LINE_AXIS_TOL   = 3     # max perpendicular deviation to call a Hough line
                        # horizontal or vertical (in px)
MERGE_SAME_LINE = 6     # merge H-lines whose y differs by ≤ this (or V
                        # lines whose x differs by ≤ this) into one line
# Rectangle pairing tolerances.
EDGE_SNAP       = 20    # H endpoints within this of V x are "aligned"
OVERLAP_MIN     = 0.70  # top/bottom H-lines must overlap in x by >= this frac
V_COVERAGE_MIN  = 0.80  # union of left (and right) V-segments must cover
                        # at least this fraction of the rect height.
                        # High value means we don't pair a short V with
                        # a tall rect — it must actually bracket it.
H_COVERAGE_MIN  = 0.80  # same test applied to H-lines on top/bottom edges

# Contour filters (for hollow rectangle outlines).
MIN_AREA         = 8_000       # px² bbox area
MIN_DIM          = 40           # px, each side
ASPECT_MIN       = 0.05
ASPECT_MAX       = 20.0


def trace_one(binary, ch, sx, sy, sdir, label,
              allow_dashed=False, short_arm=False):
    H, W = binary.shape
    if not (0 <= sx < W and 0 <= sy < H):
        return {'paths': []}
    cx, cy = find_center(binary, sx, sy, ORIENT[sdir])
    paths, _, _ = trace_slope(
        binary, cx, cy, sdir, ch, label,
        allow_dashed=allow_dashed, short_arm=short_arm)
    return {'paths': paths}


def gather_all_paths(binary, anchors):
    """Re-run every template's seeds and collect every polyline segment."""
    ch = Crosshair()
    shared_rows = find_shared_row_ys(_collect_terminal_like_anchors(anchors))
    all_paths = []  # flat list of path-segments

    def add(result):
        all_paths.extend(result['paths'])

    for a in find_anchors(anchors, CB_TEMPLATE['label_text']):
        tpl = resolve_template(CB_TEMPLATE, a)
        for _, (sx, sy, sdir) in tpl['seeds'].items():
            add(trace_one(binary, ch, sx, sy, sdir, 'cb'))

    for a in find_anchors_by_prefix(anchors, PB_TEMPLATE['label_prefix']):
        tpl = resolve_template(PB_TEMPLATE, a)
        for _, (sx, sy, sdir) in tpl['seeds'].items():
            add(trace_one(binary, ch, sx, sy, sdir, 'pb'))

    for a in find_anchors_by_regex(anchors, XREF_TEMPLATE['label_regex']):
        tpl = resolve_xref_template(XREF_TEMPLATE, a)
        for _, (sx, sy, sdir) in tpl['seeds'].items():
            add(trace_one(binary, ch, sx, sy, sdir, 'xref'))

    for a in find_anchors_by_any_regex(anchors, TERMINAL_TEMPLATE['label_regexes']):
        tpl = resolve_terminal_template(
            TERMINAL_TEMPLATE, a, binary=binary, ch=ch, shared_row_ys=shared_rows)
        for _, (sx, sy, sdir) in tpl['seeds'].items():
            add(trace_one(binary, ch, sx, sy, sdir, 'term'))

    pe_dash = PE_TEMPLATE.get('allow_dashed', False)
    for a in find_anchors_by_regex(anchors, PE_TEMPLATE['label_regex']):
        tpl = resolve_terminal_template(
            PE_TEMPLATE, a, binary=binary, ch=ch, shared_row_ys=shared_rows)
        for _, (sx, sy, sdir) in tpl['seeds'].items():
            add(trace_one(binary, ch, sx, sy, sdir, 'pe', allow_dashed=pe_dash))

    bus_dash = PE_BUSBAR_TEMPLATE.get('allow_dashed', False)
    for a in find_anchors_by_regex(anchors, PE_BUSBAR_TEMPLATE['label_regex']):
        tpl = resolve_pe_busbar_template(PE_BUSBAR_TEMPLATE, a)
        for _, (sx, sy, sdir) in tpl['seeds'].items():
            add(trace_one(binary, ch, sx, sy, sdir, 'busbar',
                          allow_dashed=bus_dash))

    ct_dash = CT_TEMPLATE.get('allow_dashed', False)
    ct_short = CT_TEMPLATE.get('short_arm', False)
    for a in find_anchors_by_regex(anchors, CT_TEMPLATE['label_regex']):
        tpl = resolve_ct_template(CT_TEMPLATE, a, binary)
        for _, (sx, sy, sdir) in tpl['seeds'].items():
            add(trace_one(binary, ch, sx, sy, sdir, 'ct',
                          allow_dashed=ct_dash, short_arm=ct_short))

    pew_dash = PE_WIRE_LABEL_TEMPLATE.get('allow_dashed', False)
    for a in find_anchors_by_regex(anchors, PE_WIRE_LABEL_TEMPLATE['label_regex']):
        tpl = resolve_pe_wire_label_template(
            PE_WIRE_LABEL_TEMPLATE, a, binary=binary)
        for _, (sx, sy, sdir) in tpl['seeds'].items():
            add(trace_one(binary, ch, sx, sy, sdir, 'pe_wire',
                          allow_dashed=pew_dash))

    return all_paths


def make_wire_mask(shape, paths, thickness=WIRE_MASK_THICKNESS):
    """Binary mask where every traced wire pixel = 255."""
    mask = np.zeros(shape, dtype=np.uint8)
    for seg in paths:
        for j in range(len(seg) - 1):
            cv2.line(mask, seg[j], seg[j + 1], 255, thickness)
    return mask


def mask_text(binary, anchors, pad=TEXT_MASK_PAD):
    """Paint OCR text bboxes black (0 = background) on the inverted binary."""
    H, W = binary.shape
    for a in anchors:
        x0 = max(0, a['x'] - pad)
        y0 = max(0, a['y'] - pad)
        x1 = min(W, a['x'] + a['width'] + pad)
        y1 = min(H, a['y'] + a['height'] + pad)
        binary[y0:y1, x0:x1] = 0
    return binary


def split_and_merge_hough(hough, shape):
    """Split Hough segments into H / V by slope, then merge collinear runs."""
    h_segs, v_segs = [], []
    if hough is None:
        return h_segs, v_segs
    for line in hough:
        x1, y1, x2, y2 = line[0]
        if abs(y1 - y2) <= LINE_AXIS_TOL:
            lo, hi = sorted((int(x1), int(x2)))
            h_segs.append((lo, hi, int((y1 + y2) // 2)))
        elif abs(x1 - x2) <= LINE_AXIS_TOL:
            lo, hi = sorted((int(y1), int(y2)))
            v_segs.append((int((x1 + x2) // 2), lo, hi))
    return _merge_h(h_segs), _merge_v(v_segs)


def _merge_h(segs):
    """Group H-segments by y (within MERGE_SAME_LINE) and merge x-ranges."""
    if not segs:
        return []
    segs = sorted(segs, key=lambda s: (s[2], s[0]))
    groups = []
    current = [segs[0]]
    for s in segs[1:]:
        if abs(s[2] - current[-1][2]) <= MERGE_SAME_LINE:
            current.append(s)
        else:
            groups.append(current)
            current = [s]
    groups.append(current)

    merged = []
    for g in groups:
        y_mid = int(np.mean([s[2] for s in g]))
        # Merge overlapping / near-touching x-intervals.
        intervals = sorted((s[0], s[1]) for s in g)
        out = [intervals[0]]
        for lo, hi in intervals[1:]:
            plo, phi = out[-1]
            if lo <= phi + HOUGH_MAX_GAP:
                out[-1] = (plo, max(phi, hi))
            else:
                out.append((lo, hi))
        for lo, hi in out:
            if hi - lo >= MIN_LINE_LEN:
                merged.append((int(lo), int(hi), y_mid))
    return merged


def _merge_v(segs):
    if not segs:
        return []
    segs = sorted(segs, key=lambda s: (s[0], s[1]))
    groups = []
    current = [segs[0]]
    for s in segs[1:]:
        if abs(s[0] - current[-1][0]) <= MERGE_SAME_LINE:
            current.append(s)
        else:
            groups.append(current)
            current = [s]
    groups.append(current)

    merged = []
    for g in groups:
        x_mid = int(np.mean([s[0] for s in g]))
        intervals = sorted((s[1], s[2]) for s in g)
        out = [intervals[0]]
        for lo, hi in intervals[1:]:
            plo, phi = out[-1]
            if lo <= phi + HOUGH_MAX_GAP:
                out[-1] = (plo, max(phi, hi))
            else:
                out.append((lo, hi))
        for lo, hi in out:
            if hi - lo >= MIN_LINE_LEN:
                merged.append((x_mid, int(lo), int(hi)))
    return merged


def extract_h_segments(mask):
    """Extract horizontal line segments from a thin horizontal-only mask.

    A "line" is a connected component whose width >> height. We tolerate
    some thickness — a stitched dashed line can be several px tall if the
    source outline had anti-aliasing or near-parallel duplicates."""
    num, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    segs = []
    for i in range(1, num):
        x, y, w, h, _ = stats[i]
        if w < MIN_LINE_LEN:
            continue
        if h > max(20, w // 8):   # reject blobs that aren't "horizontal-ish"
            continue
        segs.append((int(x), int(x + w), int(y + h // 2)))
    return segs


def extract_v_segments(mask):
    num, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    segs = []
    for i in range(1, num):
        x, y, w, h, _ = stats[i]
        if h < MIN_LINE_LEN:
            continue
        if w > max(20, h // 8):
            continue
        segs.append((int(x + w // 2), int(y), int(y + h)))
    return segs


def _overlap_frac(a0, a1, b0, b1):
    lo = max(a0, b0)
    hi = min(a1, b1)
    if hi <= lo:
        return 0.0
    inter = hi - lo
    return inter / min(a1 - a0, b1 - b0)


def _v_coverage(v_segs, y_top, y_bot):
    """Fraction of [y_top, y_bot] covered by the union of v_segs's y-ranges."""
    total = y_bot - y_top
    if total <= 0:
        return 0.0
    intervals = []
    for (_, vy0, vy1) in v_segs:
        a = max(vy0, y_top)
        b = min(vy1, y_bot)
        if b > a:
            intervals.append((a, b))
    if not intervals:
        return 0.0
    intervals.sort()
    merged = [intervals[0]]
    for a, b in intervals[1:]:
        pa, pb = merged[-1]
        if a <= pb:
            merged[-1] = (pa, max(pb, b))
        else:
            merged.append((a, b))
    covered = sum(b - a for a, b in merged)
    return covered / total


def _group_v_lines_by_x(v_lines):
    """Cluster V-lines by x-position (within EDGE_SNAP)."""
    if not v_lines:
        return []
    v_sorted = sorted(v_lines, key=lambda v: v[0])
    groups = [[v_sorted[0]]]
    for v in v_sorted[1:]:
        if v[0] - groups[-1][-1][0] <= EDGE_SNAP:
            groups[-1].append(v)
        else:
            groups.append([v])
    return [(int(np.mean([v[0] for v in g])), g) for g in groups]


def pair_rectangles(h_lines, v_lines, shape):
    """Form rectangle candidates by pairing H + V line segments.

    For each top-H / bot-H pair whose x-ranges match closely:
      - Define the rect x-range from the H-endpoint overlap.
      - Score the 4 edges (top-H coverage, bot-H coverage, left-V, right-V).
      - Accept if ≥3 of 4 edges are well-supported (user noted rectangle
        outlines usually have 2-3 complete corners — a missing V edge is
        fine if both H-lines end together at that x).
    """
    v_groups = _group_v_lines_by_x(v_lines)

    rects = []
    seen = set()
    h_lines_sorted = sorted(h_lines, key=lambda s: s[2])
    for i, (x0h, x1h, y_top) in enumerate(h_lines_sorted):
        for j in range(i + 1, len(h_lines_sorted)):
            (x0b, x1b, y_bot) = h_lines_sorted[j]
            if y_bot - y_top < MIN_DIM:
                continue
            # Require the two H-lines to SHARE endpoints, not merely overlap.
            # This keeps us from pairing an outer frame top with an inner
            # component bottom that happens to fit within the top's x-range.
            if (abs(x0h - x0b) > EDGE_SNAP * 3 or
                abs(x1h - x1b) > EDGE_SNAP * 3):
                # Fall back to overlap check — it might still be a valid
                # pair if one H is slightly shorter than the other.
                if _overlap_frac(x0h, x1h, x0b, x1b) < 0.90:
                    continue
            rx0 = max(x0h, x0b)
            rx1 = min(x1h, x1b)
            if rx1 - rx0 < MIN_DIM:
                continue

            # Edge support tests.
            # Top/bot H — by construction they span [rx0, rx1], so score=1.
            h_top_ok = True
            h_bot_ok = True

            # Left V — need a V-group near rx0 covering (y_top, y_bot).
            left_v_x = None
            right_v_x = None
            for gx, g in v_groups:
                if abs(gx - rx0) <= EDGE_SNAP * 2:
                    if _v_coverage(g, y_top, y_bot) >= V_COVERAGE_MIN:
                        if left_v_x is None or abs(gx - rx0) < abs(left_v_x - rx0):
                            left_v_x = gx
                if abs(gx - rx1) <= EDGE_SNAP * 2:
                    if _v_coverage(g, y_top, y_bot) >= V_COVERAGE_MIN:
                        if right_v_x is None or abs(gx - rx1) < abs(right_v_x - rx1):
                            right_v_x = gx

            edges_supported = (
                h_top_ok + h_bot_ok +
                (left_v_x is not None) +
                (right_v_x is not None))
            if edges_supported < 3:
                continue
            # For the missing edge, use the H-overlap boundary. rx0/rx1
            # are shared by BOTH top and bot H-lines, so this is a real
            # boundary even without a V-line there.
            left_x = left_v_x if left_v_x is not None else rx0
            right_x = right_v_x if right_v_x is not None else rx1

            w = right_x - left_x
            h = y_bot - y_top
            if w < MIN_DIM or h < MIN_DIM:
                continue
            area = w * h
            if area < MIN_AREA:
                continue
            aspect = w / h
            if aspect < ASPECT_MIN or aspect > ASPECT_MAX:
                continue

            bbox = (left_x, y_top, right_x, y_bot)
            if bbox in seen:
                continue
            seen.add(bbox)
            rects.append({
                'bbox': [int(left_x), int(y_top),
                         int(right_x), int(y_bot)],
                'area': int(area),
                'aspect_ratio': round(aspect, 3),
                'edges': int(edges_supported),
            })
    rects = dedupe(rects)
    return rects


def dedupe(rects, iou_threshold=0.85, edge_slack=8):
    """Drop near-duplicates and rects strictly nested in an accepted parent
    that share ANY one edge with it.

    Motivation: a true sub-component (PM1 inside MACHINE HOUSE) doesn't
    share edges with its parent — it sits freely inside. Artifacts from
    component symbols (the heater coil's zig-zag lines, terminal blocks)
    borrow one edge from their parent enclosure.
    """
    kept = []
    for r in sorted(rects, key=lambda x: -x['area']):
        ax0, ay0, ax1, ay1 = r['bbox']
        drop = False
        for k in kept:
            if _iou(r['bbox'], k['bbox']) > iou_threshold:
                drop = True
                break
            bx0, by0, bx1, by1 = k['bbox']
            contained = (bx0 - 3 <= ax0 and bx1 + 3 >= ax1 and
                         by0 - 3 <= ay0 and by1 + 3 >= ay1)
            if not contained:
                continue
            shares_any_edge = (
                abs(ax0 - bx0) <= edge_slack or
                abs(ax1 - bx1) <= edge_slack or
                abs(ay0 - by0) <= edge_slack or
                abs(ay1 - by1) <= edge_slack)
            if shares_any_edge:
                drop = True
                break
        if not drop:
            kept.append(r)
    return kept


def _iou(a, b):
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax1, bx1), min(ay1, by1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    union = (ax1 - ax0) * (ay1 - ay0) + (bx1 - bx0) * (by1 - by0) - inter
    return inter / union if union else 0.0


def drop_wire_pierced(rects, paths, narrow_max=120, edge_slack=6):
    """Drop narrow rects that have a traced wire running vertically through
    their center column. These come from symbol innards (heater coils,
    transformer zig-zags) where the central wire is traced but the symbol's
    parallel horizontal strokes on either side form spurious rectangles.
    """
    # Gather every traced pixel for fast x-lookup.
    path_pixels = []
    for seg in paths:
        path_pixels.extend(seg)
    if not path_pixels:
        return rects

    # Build a per-x-column set of y values by bucketing (cheap enough
    # for ~75k pixels).
    by_x = {}
    for (x, y) in path_pixels:
        by_x.setdefault(x, []).append(y)

    kept = []
    for r in rects:
        x0, y0, x1, y1 = r['bbox']
        w = x1 - x0
        if w > narrow_max:
            kept.append(r)
            continue
        cx = (x0 + x1) // 2
        pierced = False
        for x in range(cx - edge_slack, cx + edge_slack + 1):
            ys = by_x.get(x)
            if not ys:
                continue
            # Any traced-wire y within the rect's vertical span?
            if any(y0 <= y <= y1 for y in ys):
                pierced = True
                break
        if not pierced:
            kept.append(r)
    return kept


def anchor_to_labels(rects, anchors):
    for r in rects:
        x0, y0, x1, y1 = r['bbox']
        inside = [a for a in anchors
                  if x0 <= a['cx'] <= x1 and y0 <= a['cy'] <= y1]
        if inside:
            # Pick the "shortest" label text as the primary component id.
            best = min(inside, key=lambda a: (len(a['text']), a['cx']))
            r['anchor_label'] = best['text']
            r['anchor_inside'] = True
        else:
            cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
            nearest = min(
                anchors,
                key=lambda a: (a['cx'] - cx) ** 2 + (a['cy'] - cy) ** 2)
            dx = nearest['cx'] - cx
            dy = nearest['cy'] - cy
            r['anchor_label'] = nearest['text']
            r['anchor_inside'] = False
            r['anchor_distance'] = int((dx * dx + dy * dy) ** 0.5)
    return rects


def annotate(img, rects):
    vis = img.copy()
    for i, r in enumerate(rects):
        x0, y0, x1, y1 = r['bbox']
        color = (0, 200, 0) if r.get('anchor_inside') else (0, 165, 255)
        cv2.rectangle(vis, (x0, y0), (x1, y1), color, 4)
        label = r.get('anchor_label', '?')
        txt = f"{i+1}:{label}"
        cv2.putText(vis, txt, (x0 + 6, y0 + 26),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, color, 2)
    return vis


def _derive_sheet_label(image_path: Path) -> str:
    """Extract a sheet identifier from filenames like '10_sheet_101.png'."""
    stem = image_path.stem
    parts = stem.split('_sheet_')
    if len(parts) == 2 and parts[1]:
        return parts[1]
    return stem


def main():
    ap = argparse.ArgumentParser(
        description='Detect component rectangles on a cropped schematic sheet.')
    ap.add_argument('--image', required=True,
                    help='Cropped schematic PNG (e.g. pipeline_500dpi/10_sheet_101.png)')
    ap.add_argument('--csv', required=True,
                    help='Paragraphs CSV for the same sheet (text anchors).')
    ap.add_argument('--outdir', required=True,
                    help='Directory for outputs. Created if missing.')
    ap.add_argument('--sheet', default=None,
                    help='Sheet identifier to record in the JSON output. '
                         'Derived from the image filename if omitted.')
    args = ap.parse_args()

    image_path = Path(args.image)
    csv_path   = Path(args.csv)
    out_dir    = Path(args.outdir)
    sheet_id   = args.sheet or _derive_sheet_label(image_path)
    stem       = image_path.stem

    out_dir.mkdir(parents=True, exist_ok=True)
    out_png   = out_dir / f'{stem}_rectangles.png'
    out_json  = out_dir / f'{stem}_rectangles.json'
    out_lines = out_dir / f'{stem}_lines.png'

    img = cv2.imread(str(image_path))
    if img is None:
        print(f'cannot load {image_path}')
        sys.exit(1)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    _, binary = cv2.threshold(gray, 140, 255, cv2.THRESH_BINARY_INV)

    anchors = load_text_anchors(str(csv_path))
    print(f'Image: {img.shape[1]}x{img.shape[0]}   anchors: {len(anchors)}')

    print('Gathering trace paths…')
    paths = gather_all_paths(binary, anchors)
    n_pixels = sum(len(seg) for seg in paths)
    print(f'  {len(paths)} segments  ({n_pixels} points)')

    wire_mask = make_wire_mask(binary.shape, paths)
    residual = binary.copy()
    residual[wire_mask > 0] = 0   # remove wires

    residual = mask_text(residual, anchors)

    # Probabilistic Hough finds line segments directly and handles dashes
    # via maxLineGap. Much more robust than morphological stitching when
    # dashes of different components are close together.
    hough = cv2.HoughLinesP(
        residual, rho=1, theta=np.pi / 180,
        threshold=HOUGH_THRESHOLD,
        minLineLength=HOUGH_MIN_LEN,
        maxLineGap=HOUGH_MAX_GAP)
    h_lines, v_lines = split_and_merge_hough(hough, residual.shape)

    # Write a debug visualization of the detected lines.
    lvis = np.zeros_like(residual)
    for (x0, x1, y) in h_lines:
        cv2.line(lvis, (x0, y), (x1, y), 255, 2)
    for (x, y0, y1) in v_lines:
        cv2.line(lvis, (x, y0), (x, y1), 255, 2)
    cv2.imwrite(str(out_lines), lvis)
    print(f'Line segments: {len(h_lines)} H, {len(v_lines)} V')
    for (x0, x1, y) in sorted(h_lines, key=lambda s: -(s[1] - s[0]))[:20]:
        print(f'  H  x={x0:>4d}..{x1:>4d}  y={y:>4d}  len={x1-x0:>4d}')
    for (x, y0, y1) in sorted(v_lines, key=lambda s: -(s[2] - s[1]))[:20]:
        print(f'  V  x={x:>4d}  y={y0:>4d}..{y1:>4d}  len={y1-y0:>4d}')

    rects = pair_rectangles(h_lines, v_lines, residual.shape)
    rects = drop_wire_pierced(rects, paths)
    rects = anchor_to_labels(rects, anchors)
    print(f'Detected rectangles: {len(rects)}')

    vis = annotate(img, rects)
    cv2.imwrite(str(out_png), vis)
    with open(out_json, 'w') as f:
        json.dump({'sheet': sheet_id, 'rectangles': rects}, f, indent=2)
    print(f'Saved: {out_png}')
    print(f'Saved: {out_json}')


if __name__ == '__main__':
    main()
