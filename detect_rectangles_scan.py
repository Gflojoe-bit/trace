#!/usr/bin/env python3
"""Pixel-scan rectangle detector.

Pipeline: residual (binary - wire mask - text mask - glyph cluster sensor)
-> per-pixel run-length rule -> connected components -> global gap merge
with V-blocker -> H x V grid intersection (rectangle assembly).

Stages:
  1. Build masked binary (residual = ink minus wires minus text bboxes).
  2. Text "sensor": find glyph-cluster components in the residual; zero
     them (catches OCR misses) and remember their boxes (filters
     ambiguous lines).
  3. Per-pixel rule: for each ink pixel compute h_run / v_run with gap
     bridging; pixel is on H-line iff h_run >= L_MIN and h_run > v_run
     (mirror for V). Connected components on each mask gives raw line
     segments — gap pixels stay in the mask so dashes form one CC.
  4. Global gap merge with V-blocker: fuse same-axis line segments whose
     end-to-start gap <= MAX_INTRA_GAP, unless a perpendicular line
     spans the gap region (which would mean it's a real cabinet boundary).
  5. Rectangle assembly: H x V grid intersection. Pair every (H_top,
     H_bot) of H lines, find V lines that span both ys, pair (V_left,
     V_right) and emit the bbox if all 4 corners agree within tolerance.

Coverage threshold (SIDE_COVERAGE) is left at None: every closed 4-corner
shape is accepted. Set later if borderline filtering is needed.
"""

import argparse
import json
import sys
from pathlib import Path
from collections import defaultdict

import cv2
import numpy as np

# ---- masking ----
BINARY_THRESH       = 140
WIRE_MASK_THICKNESS = 12
TEXT_PAD            = 1

# ---- text sensor ----
GLYPH_H_RANGE   = (12, 60)   # min/max component height to count as glyph
GLYPH_W_MAX     = 60         # max component width to count as glyph
GLYPH_NEIGHBOUR_RADIUS = 40  # px — need >=2 similar-size neighbours within this
GLYPH_NEIGHBOUR_MIN    = 2
LINE_TEXT_OVERLAP_FRAC = 0.40  # drop a line if >40% of its length sits on
                                # flagged glyph regions

# ---- per-pixel rule (derived from residual_measurements.json) ----
# Each ink pixel is "on a horizontal line" if the contiguous ink run along its
# row (bridging gaps <=GAP_BRIDGE) has length >= L_MIN AND the row-run is
# longer than its column-run. Same for vertical with axes swapped. After the
# rule, connected components on each mask gives line segments.
#
# Numbers picked from measure_residual.py output across sheets 101/102/103:
#   - p90 of per-row runs <=13 px, p99 <=217 px; cabinet outlines are 1000s.
#   - p90 of per-col runs <=7 px, p99 <=76 px; cabinet sides are 100s-1000s.
#   - L_MIN=90 sits well above the noise (text/symbol/wire stub) and well
#     below the shortest real line.
#   - GAP_BRIDGE=30 matches dash spacing per user spec.
GAP_BRIDGE     = 30
L_MIN          = 90

# ---- corner / rectangle ----
# Tolerance for corner-agreement check inside the H x V grid assembly.
CORNER_TOL      = 25
# Slack on V-line span check — V must span (ya - SNAP) .. (yb + SNAP).
SNAP            = 25
# When looking for V-lines that frame a rectangle between two H lines, allow
# V-line x to extend beyond the H intersection by this much. Catches cases
# where an H-line is slightly shorter than the V it should bound.
METHOD_B_X_PAD  = 75
MIN_DIM         = 85  # smallest rectangle side
SIDE_BAND       = 8   # perp tolerance for binding a line to a side
MAX_INTRA_GAP   = 600 # in-bbox gap-fill: merge two same-edge fragments inside
                      # a candidate rectangle if the end-to-start gap <= this
NODE_TOL        = 12  # how close a perpendicular-line endpoint must be to the
                      # blocker line's endpoint to count as a connection.
                      # Used to distinguish a real divider (V terminates on
                      # H-lines at both ends) from a wire (one end runs free).
SIDE_COVERAGE   = None  # TBD — set after seeing first runs


# ---------------- masking ----------------

def build_residual(img, seg_data, page_data):
    """Binary inverted, minus wire mask, minus glyph bbox mask."""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    _, binary = cv2.threshold(gray, BINARY_THRESH, 255, cv2.THRESH_BINARY_INV)
    H, W = binary.shape

    wire_mask = np.zeros_like(binary)
    for seg in seg_data.get('segments', []):
        for sub in seg.get('sub_paths', []):
            pts = [(int(x), int(y)) for x, y in sub]
            for i in range(len(pts) - 1):
                cv2.line(wire_mask, pts[i], pts[i + 1], 255,
                         WIRE_MASK_THICKNESS)

    residual = binary.copy()
    residual[wire_mask > 0] = 0

    for d in page_data.get('detections', []):
        x0 = max(0, d['x'] - TEXT_PAD)
        y0 = max(0, d['y'] - TEXT_PAD)
        x1 = min(W, d['x'] + d['width']  + TEXT_PAD)
        y1 = min(H, d['y'] + d['height'] + TEXT_PAD)
        residual[y0:y1, x0:x1] = 0

    for p in page_data.get('paragraphs', []):
        x0 = max(0, p['x'])
        y0 = max(0, p['y'])
        x1 = min(W, p['x'] + p['width'])
        y1 = min(H, p['y'] + p['height'])
        residual[y0:y1, x0:x1] = 0

    return binary, residual


# ---------------- text sensor ----------------

def find_glyph_clusters(residual):
    """Connected-components pass on residual to find leftover text-like blobs.

    Returns (zeroed_residual, list_of_glyph_boxes).
    """
    n_lbl, lbls, stats, _ = cv2.connectedComponentsWithStats(residual, 8)
    centres = []
    boxes = []
    for i in range(1, n_lbl):
        x, y, w, h, _ = stats[i]
        if not (GLYPH_H_RANGE[0] <= h <= GLYPH_H_RANGE[1]):
            continue
        if w > GLYPH_W_MAX:
            continue
        centres.append((x + w / 2, y + h / 2, h))
        boxes.append((i, x, y, w, h))

    if not centres:
        return residual, []

    cx = np.array([c[0] for c in centres])
    cy = np.array([c[1] for c in centres])
    ch = np.array([c[2] for c in centres])

    flagged_lbls = []
    flagged_boxes = []
    for i, (label, x, y, w, h) in enumerate(boxes):
        dx = cx - centres[i][0]
        dy = cy - centres[i][1]
        dist2 = dx * dx + dy * dy
        size_close = np.abs(ch - h) <= max(4, h * 0.35)
        near = (dist2 <= GLYPH_NEIGHBOUR_RADIUS ** 2) & size_close
        # subtract self
        if int(near.sum()) - 1 >= GLYPH_NEIGHBOUR_MIN:
            flagged_lbls.append(label)
            flagged_boxes.append((x, y, w, h))

    if not flagged_lbls:
        return residual, []

    flagged_set = set(flagged_lbls)
    mask = np.isin(lbls, list(flagged_set))
    out = residual.copy()
    out[mask] = 0
    return out, flagged_boxes


def line_overlaps_text(line_axis, line_a, line_b, lo, hi, glyph_boxes):
    """For a horizontal line on row y=line_axis from x=lo..hi (or vertical
    on col=line_axis from y=lo..hi), return covered_fraction.
    """
    if not glyph_boxes:
        return 0.0
    total = max(1, hi - lo)
    covered = 0
    if line_a == 'h':
        y = line_axis
        for (gx, gy, gw, gh) in glyph_boxes:
            if y < gy or y > gy + gh:
                continue
            a = max(lo, gx)
            b = min(hi, gx + gw)
            if b > a:
                covered += b - a
    else:
        x = line_axis
        for (gx, gy, gw, gh) in glyph_boxes:
            if x < gx or x > gx + gw:
                continue
            a = max(lo, gy)
            b = min(hi, gy + gh)
            if b > a:
                covered += b - a
    return covered / total


# ---------------- per-pixel rule line extraction ----------------

def compute_run_lengths(binary, axis, gap):
    """For each ink pixel return the length of the contiguous run it sits in
    along `axis`, where contiguous means gaps <= `gap` are bridged.

    axis=1 -> per-row (horizontal runs).
    axis=0 -> per-column (vertical runs).

    Output shape == binary shape; non-ink pixels stay 0.
    """
    H, W = binary.shape
    out = np.zeros((H, W), dtype=np.int32)
    if axis == 1:
        for y in range(H):
            ink = np.flatnonzero(binary[y, :])
            if ink.size == 0:
                continue
            run_start = int(ink[0])
            run_end = int(ink[0])
            for xv in ink[1:]:
                x = int(xv)
                if x - run_end <= gap + 1:
                    run_end = x
                else:
                    length = run_end - run_start + 1
                    out[y, run_start:run_end + 1] = length
                    run_start = x
                    run_end = x
            length = run_end - run_start + 1
            out[y, run_start:run_end + 1] = length
    else:
        for x in range(W):
            ink = np.flatnonzero(binary[:, x])
            if ink.size == 0:
                continue
            run_start = int(ink[0])
            run_end = int(ink[0])
            for yv in ink[1:]:
                y = int(yv)
                if y - run_end <= gap + 1:
                    run_end = y
                else:
                    length = run_end - run_start + 1
                    out[run_start:run_end + 1, x] = length
                    run_start = y
                    run_end = y
            length = run_end - run_start + 1
            out[run_start:run_end + 1, x] = length
    return out


def scan_lines(residual, glyph_boxes):
    """Per-pixel rule:
       - h_run = horizontal run length at this pixel (gap-bridged)
       - v_run = vertical run length at this pixel (gap-bridged)
       - pixel is on H-line if h_run >= L_MIN and h_run > v_run
       - pixel is on V-line if v_run >= L_MIN and v_run > h_run
    Connected components on each mask gives line segments.
    """
    h_run = compute_run_lengths(residual, axis=1, gap=GAP_BRIDGE)
    v_run = compute_run_lengths(residual, axis=0, gap=GAP_BRIDGE)

    # No is_ink filter on the mask — compute_run_lengths already assigns the
    # bridged-span length to every pixel from run_start to run_end (including
    # the gap pixels between dashes). Keeping them in the mask is what makes
    # the dashes connect into one component during CC.
    h_line_mask = ((h_run >= L_MIN) & (h_run > v_run)).astype(np.uint8)
    v_line_mask = ((v_run >= L_MIN) & (v_run > h_run)).astype(np.uint8)

    h_lines = []
    n, _, stats, _ = cv2.connectedComponentsWithStats(h_line_mask, 8)
    for i in range(1, n):
        x, y, w, h, _ = stats[i]
        if w < L_MIN:
            continue
        y_centroid = int(y + h // 2)
        h_lines.append((int(x), int(x + w - 1), y_centroid))

    v_lines = []
    n, _, stats, _ = cv2.connectedComponentsWithStats(v_line_mask, 8)
    for i in range(1, n):
        x, y, w, h, _ = stats[i]
        if h < L_MIN:
            continue
        x_centroid = int(x + w // 2)
        v_lines.append((x_centroid, int(y), int(y + h - 1)))

    # text-overlap filter: drop lines whose bbox overlaps flagged glyphs >40%
    h_lines = [
        (lo, hi, y) for (lo, hi, y) in h_lines
        if line_overlaps_text(y, 'h', None, lo, hi, glyph_boxes)
           < LINE_TEXT_OVERLAP_FRAC
    ]
    v_lines = [
        (x, lo, hi) for (x, lo, hi) in v_lines
        if line_overlaps_text(x, 'v', None, lo, hi, glyph_boxes)
           < LINE_TEXT_OVERLAP_FRAC
    ]
    return h_lines, v_lines


# ---------------- global line merge (gap-fill in line list) ----------------

def _h_at(h_lines, vx, vy):
    """Is there an H-line whose y is within NODE_TOL of vy AND whose x range
    contains vx (with SIDE_BAND tolerance)? Used to test whether a V-line's
    endpoint terminates on an H-line."""
    for (hx0, hx1, hy) in h_lines:
        if abs(hy - vy) > NODE_TOL:
            continue
        if hx0 - SIDE_BAND <= vx <= hx1 + SIDE_BAND:
            return True
    return False


def _v_at(v_lines, hx, hy):
    """Mirror: is there a V-line whose x is within NODE_TOL of hx AND whose y
    range contains hy (with SIDE_BAND tolerance)?"""
    for (vx, vy0, vy1) in v_lines:
        if abs(vx - hx) > NODE_TOL:
            continue
        if vy0 - SIDE_BAND <= hy <= vy1 + SIDE_BAND:
            return True
    return False


def _v_blocks_h_gap(v_lines, h_lines, y, gap_lo, gap_hi):
    """A V-line blocks an H-merge ONLY IF it's a real divider — meaning both
    of its endpoints terminate on H-lines. A V-line with one (or zero) end
    running free is a wire (or wire stub) and shouldn't block.

    The candidate V must:
      - sit in the gap (x within (gap_lo, gap_hi) ± SIDE_BAND)
      - cross the merge y (vy0 ± SIDE_BAND <= y <= vy1 + SIDE_BAND)
      - have an H-line at BOTH endpoints (vy0 and vy1) at x = vx
    """
    lo = gap_lo - SIDE_BAND
    hi = gap_hi + SIDE_BAND
    for (vx, vy0, vy1) in v_lines:
        if not (lo <= vx <= hi):
            continue
        if not (vy0 - SIDE_BAND <= y <= vy1 + SIDE_BAND):
            continue
        # both endpoints must be on an H-line for this to be a divider
        if _h_at(h_lines, vx, vy0) and _h_at(h_lines, vx, vy1):
            return True
    return False


def _h_blocks_v_gap(h_lines, v_lines, x, gap_lo, gap_hi):
    """Mirror of the V-blocker for V-merges. Currently V-merge does NOT call
    this (per earlier decision — see merge_lines_globally), but kept for
    symmetry in case we re-enable it later."""
    lo = gap_lo - SIDE_BAND
    hi = gap_hi + SIDE_BAND
    for (hx0, hx1, hy) in h_lines:
        if not (lo <= hy <= hi):
            continue
        if not (hx0 - SIDE_BAND <= x <= hx1 + SIDE_BAND):
            continue
        if _v_at(v_lines, hx0, hy) and _v_at(v_lines, hx1, hy):
            return True
    return False


def merge_lines_globally(h_lines, v_lines,
                         perp_tol=SIDE_BAND, max_gap=MAX_INTRA_GAP,
                         h_blockers=None, v_blockers=None):
    """Fuse same-axis line segments when they're close enough perpendicularly
    AND the along-axis end-to-start gap is <= max_gap AND no perpendicular
    line in the *blocker set* crosses that gap.

    If h_blockers / v_blockers is None, all lines act as blockers (default
    behaviour — used in pass 1 of the two-pass enumeration). Pass 2 supplies
    a filtered blocker set containing only V-lines that participate as a
    rect side in pass 1's candidates (i.e. real walls, not loose wires).
    """
    if h_blockers is None:
        h_blockers = h_lines
    if v_blockers is None:
        v_blockers = v_lines
    out_h = []
    h_sorted = sorted(h_lines, key=lambda l: (l[2], l[0]))
    used = [False] * len(h_sorted)
    for i, (hx0, hx1, hy) in enumerate(h_sorted):
        if used[i]:
            continue
        used[i] = True
        cur_x0, cur_x1, cur_y = hx0, hx1, hy
        ys = [hy]
        changed = True
        while changed:
            changed = False
            for j in range(len(h_sorted)):
                if used[j]:
                    continue
                jx0, jx1, jy = h_sorted[j]
                if abs(jy - cur_y) > perp_tol:
                    continue
                if jx0 >= cur_x1:
                    gap = jx0 - cur_x1
                    gap_lo, gap_hi = cur_x1, jx0
                elif jx1 <= cur_x0:
                    gap = cur_x0 - jx1
                    gap_lo, gap_hi = jx1, cur_x0
                else:
                    gap = 0
                    gap_lo = gap_hi = 0
                if gap > max_gap:
                    continue
                if gap > 0 and _v_blocks_h_gap(v_blockers, h_sorted, cur_y,
                                               gap_lo, gap_hi):
                    continue
                cur_x0 = min(cur_x0, jx0, jx1)
                cur_x1 = max(cur_x1, jx0, jx1)
                ys.append(jy)
                cur_y = int(round(np.mean(ys)))
                used[j] = True
                changed = True
        out_h.append((int(cur_x0), int(cur_x1), int(cur_y)))

    out_v = []
    v_sorted = sorted(v_lines, key=lambda l: (l[0], l[1]))
    usedv = [False] * len(v_sorted)
    for i, (vx, vy0, vy1) in enumerate(v_sorted):
        if usedv[i]:
            continue
        usedv[i] = True
        cur_y0, cur_y1, cur_x = vy0, vy1, vx
        xs = [vx]
        changed = True
        while changed:
            changed = False
            for j in range(len(v_sorted)):
                if usedv[j]:
                    continue
                jx, jy0, jy1 = v_sorted[j]
                if abs(jx - cur_x) > perp_tol:
                    continue
                if jy0 >= cur_y1:
                    gap = jy0 - cur_y1
                    gap_lo, gap_hi = cur_y1, jy0
                elif jy1 <= cur_y0:
                    gap = cur_y0 - jy1
                    gap_lo, gap_hi = jy1, cur_y0
                else:
                    gap = 0
                    gap_lo = gap_hi = 0
                if gap > max_gap:
                    continue
                # H-blocker dropped on V-merge: cabinets fuse horizontally
                # via H-merge across distant cabinets, but vertical-fusions of
                # split V-segments are usually safe — inner H-lines often end
                # near a V's right edge and would falsely block real vertical
                # boundaries (e.g. sheet 101 big top rect right edge at x=5084
                # split into two halves by inner MPM top edge at y=750).
                cur_y0 = min(cur_y0, jy0, jy1)
                cur_y1 = max(cur_y1, jy0, jy1)
                xs.append(jx)
                cur_x = int(round(np.mean(xs)))
                usedv[j] = True
                changed = True
        out_v.append((int(cur_x), int(cur_y0), int(cur_y1)))
    return out_h, out_v


# ---------------- two-pass wall marking ----------------

def mark_wall_lines(rects, h_lines, v_lines, perp_tol=SIDE_BAND,
                    end_tol=SNAP):
    """Identify which H-lines and V-lines act as edges of any rectangle in
    `rects`. Used by the two-pass enumeration: pass 2 only blocks merges on
    V/H lines that are real walls.

    A V is a wall if its x matches a rect's x_left or x_right (within
    perp_tol) AND its y span covers y_top..y_bot (within end_tol slack at
    each end). Mirror for H.

    Returns (h_walls, v_walls) — lists of line tuples (subsets of inputs).
    """
    h_walls = []
    v_walls = []
    for r in rects:
        if not r.get('accepted', True):
            continue
        x0, y0, x1, y1 = r['bbox']
        for v in v_lines:
            vx, vy0, vy1 = v
            if (abs(vx - x0) <= perp_tol or abs(vx - x1) <= perp_tol):
                if vy0 - end_tol <= y0 and vy1 + end_tol >= y1:
                    if v not in v_walls:
                        v_walls.append(v)
        for h in h_lines:
            hx0, hx1, hy = h
            if (abs(hy - y0) <= perp_tol or abs(hy - y1) <= perp_tol):
                if hx0 - end_tol <= x0 and hx1 + end_tol >= x1:
                    if h not in h_walls:
                        h_walls.append(h)
    return h_walls, v_walls


# ---------------- side coverage on merged lines ----------------

def best_single_line_cov(lines, side, bbox, perp_tol=SIDE_BAND,
                         intra_gap=MAX_INTRA_GAP):
    """Coverage of one side using IN-BBOX-MERGED lines.

    Steps:
      1. Pick all lines whose perp-axis position is within `perp_tol` of the
         target side AND whose along-axis range falls inside [bbox_lo, bbox_hi].
      2. Sort along-axis; merge any two consecutive segments whose end-to-start
         gap is <= `intra_gap`. This bridges fragments interrupted by text /
         crossing wires INSIDE the candidate rectangle, but not across the gap
         between separate rectangles.
      3. Pick the single merged segment with the best coverage of [x0..x1]
         (or [y0..y1] for vertical sides).

    Returns (cov_fraction, max_uncovered_at_either_end).
    """
    x0, y0, x1, y1 = bbox
    if side in ('top', 'bot'):
        target_y = y0 if side == 'top' else y1
        side_len = max(1, x1 - x0)
        # collect candidate fragments inside the bbox at the target y
        frags = []
        for (lx0, lx1, ly) in lines:
            if abs(ly - target_y) > perp_tol:
                continue
            # clip to bbox
            cx0 = max(lx0, x0)
            cx1 = min(lx1, x1)
            if cx1 <= cx0:
                continue
            frags.append((cx0, cx1))
        if not frags:
            return 0.0, side_len
        # in-bbox merge by gap
        frags.sort()
        merged = [list(frags[0])]
        for (a, b) in frags[1:]:
            pa, pb = merged[-1]
            if a - pb <= intra_gap:
                merged[-1][1] = max(pb, b)
            else:
                merged.append([a, b])
        # pick best merged span
        best_cov, best_gap = 0.0, side_len
        for (a, b) in merged:
            covered = b - a
            cov = covered / side_len
            if cov > best_cov:
                best_cov = cov
                left_gap  = max(0, a - x0)
                right_gap = max(0, x1 - b)
                best_gap = max(left_gap, right_gap)
        return best_cov, best_gap
    else:
        target_x = x0 if side == 'left' else x1
        side_len = max(1, y1 - y0)
        frags = []
        for (lx, ly0, ly1) in lines:
            if abs(lx - target_x) > perp_tol:
                continue
            cy0 = max(ly0, y0)
            cy1 = min(ly1, y1)
            if cy1 <= cy0:
                continue
            frags.append((cy0, cy1))
        if not frags:
            return 0.0, side_len
        frags.sort()
        merged = [list(frags[0])]
        for (a, b) in frags[1:]:
            pa, pb = merged[-1]
            if a - pb <= intra_gap:
                merged[-1][1] = max(pb, b)
            else:
                merged.append([a, b])
        best_cov, best_gap = 0.0, side_len
        for (a, b) in merged:
            covered = b - a
            cov = covered / side_len
            if cov > best_cov:
                best_cov = cov
                top_gap = max(0, a - y0)
                bot_gap = max(0, y1 - b)
                best_gap = max(top_gap, bot_gap)
        return best_cov, best_gap


def measure_rect(bbox, h_lines, v_lines):
    cov = {}
    gap = {}
    for s in ('top', 'bot'):
        c, g = best_single_line_cov(h_lines, s, bbox)
        cov[s] = c
        gap[s] = g
    for s in ('left', 'right'):
        c, g = best_single_line_cov(v_lines, s, bbox)
        cov[s] = c
        gap[s] = g
    return cov, gap


def passes_threshold(cov):
    if SIDE_COVERAGE is None:
        # threshold deferred — accept every closed shape so first runs reveal
        # the real coverage distribution
        return True
    return min(cov.values()) >= SIDE_COVERAGE


# ---------------- rectangle assembly (H x V grid intersection) ----------------

def enumerate_rectangles(h_lines, v_lines):
    """Direct H x V grid: pair every (h_top, h_bot) with every (v_left, v_right)
    that span both ys, accept if 4 corners agree within CORNER_TOL.

    Lines: h is (x0, x1, y), v is (x, y0, y1).
    """
    h_sorted = sorted(h_lines, key=lambda l: l[2])  # by y
    v_sorted = sorted(v_lines, key=lambda l: l[0])  # by x

    rects = []
    seen = set()
    for i in range(len(h_sorted)):
        hx0a, hx1a, ya = h_sorted[i]
        for j in range(i + 1, len(h_sorted)):
            hx0b, hx1b, yb = h_sorted[j]
            if yb - ya < MIN_DIM:
                continue
            # candidate x-range = intersection of both H lines, padded by
            # METHOD_B_X_PAD (was SNAP=25; widened to admit V-lines that sit
            # just outside one H-line's range when the other H supports them).
            x_lo = max(hx0a, hx0b) - METHOD_B_X_PAD
            x_hi = min(hx1a, hx1b) + METHOD_B_X_PAD
            if x_hi - x_lo < MIN_DIM:
                continue
            # find left and right V candidates that span both ys
            cand_v = []
            for (vx, vy0, vy1) in v_sorted:
                if vx < x_lo or vx > x_hi:
                    continue
                if vy0 - SNAP <= ya and vy1 + SNAP >= yb:
                    cand_v.append((vx, vy0, vy1))
            for li, (lx, _, _) in enumerate(cand_v):
                for ri in range(li + 1, len(cand_v)):
                    rx, _, _ = cand_v[ri]
                    if rx - lx < MIN_DIM:
                        continue
                    bbox_key = (lx, ya, rx, yb)
                    if bbox_key in seen:
                        continue
                    # require 4 corners agree (line endpoints reach the corners)
                    corners_ok = True
                    for (vx, vy0, vy1) in cand_v[li:li+1] + cand_v[ri:ri+1]:
                        if not (abs(vy0 - ya) <= CORNER_TOL or
                                abs(vy1 - ya) <= CORNER_TOL or
                                (vy0 <= ya <= vy1)):
                            corners_ok = False
                        if not (abs(vy0 - yb) <= CORNER_TOL or
                                abs(vy1 - yb) <= CORNER_TOL or
                                (vy0 <= yb <= vy1)):
                            corners_ok = False
                    if not corners_ok:
                        continue
                    seen.add(bbox_key)
                    cov, gap = measure_rect(bbox_key, h_lines, v_lines)
                    accepted = passes_threshold(cov)
                    rects.append({
                        'bbox': [int(lx), int(ya), int(rx), int(yb)],
                        'coverage': {k: round(v, 3) for k, v in cov.items()},
                        'biggest_gap': {k: int(v) for k, v in gap.items()},
                        'accepted': accepted,
                    })
    return rects


# ---------------- rendering ----------------

def render_lines(img, h_lines, v_lines, color=(255, 200, 0)):
    out = img.copy()
    for (x0, x1, y) in h_lines:
        cv2.line(out, (x0, y), (x1, y), color, 2)
    for (x, y0, y1) in v_lines:
        cv2.line(out, (x, y0), (x, y1), color, 2)
    return out


# ---------------- main ----------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--image', required=True)
    ap.add_argument('--segments-json', required=True)
    ap.add_argument('--page-json', required=True,
                    help='10_page_N_schematic.json — detections[] + paragraphs[]')
    ap.add_argument('--outdir', required=True)
    args = ap.parse_args()

    img = cv2.imread(args.image)
    if img is None:
        sys.exit(f'cv2.imread failed: {args.image}')

    seg_data  = json.loads(Path(args.segments_json).read_text())
    page_data = json.loads(Path(args.page_json).read_text())

    binary, residual = build_residual(img, seg_data, page_data)
    residual_clean, glyph_boxes = find_glyph_clusters(residual)
    print(f'Glyph clusters flagged: {len(glyph_boxes)}')

    h_lines_raw, v_lines_raw = scan_lines(residual_clean, glyph_boxes)
    print(f'Raw CC lines: {len(h_lines_raw)} H, {len(v_lines_raw)} V')

    # Two-pass enumeration:
    # Pass 1: loose merge (no blockers) → enumerate candidates → mark which
    #         V-lines actually act as a rect wall.
    # Pass 2: tight merge (only marked walls block) → final enumeration.
    h_loose, v_loose = merge_lines_globally(h_lines_raw, v_lines_raw,
                                             h_blockers=[], v_blockers=[])
    print(f'Pass 1 loose merge: {len(h_loose)} H, {len(v_loose)} V')
    rects_loose = enumerate_rectangles(h_loose, v_loose)
    h_walls, v_walls = mark_wall_lines(rects_loose, h_loose, v_loose)
    print(f'Pass 1 candidates: {len(rects_loose)}; '
          f'walls marked: {len(h_walls)} H, {len(v_walls)} V')

    h_lines, v_lines = merge_lines_globally(h_lines_raw, v_lines_raw,
                                             h_blockers=h_walls,
                                             v_blockers=v_walls)
    print(f'Pass 2 tight merge: {len(h_lines)} H, {len(v_lines)} V')

    rects = enumerate_rectangles(h_lines, v_lines)
    accepted_count = sum(1 for r in rects if r['accepted'])
    print(f'Rectangles: {len(rects)} (accepted: {accepted_count})')
    for i, r in enumerate(rects):
        flag = 'OK' if r['accepted'] else '  '
        print(f'  {flag} #{i+1} {r["bbox"]} cov={r["coverage"]} '
              f'gap={r["biggest_gap"]}')

    # Per-sheet folder: <outdir>/sheet<N>/  (derived from the trailing digits
    # of the input PNG stem — '10_sheet_102' -> 'sheet102').
    stem = Path(args.image).stem
    digits = ''.join(c for c in stem if c.isdigit())
    sheet_short = f'sheet{digits[-3:] if len(digits) >= 3 else digits}'
    out_dir = Path(args.outdir) / sheet_short
    out_dir.mkdir(parents=True, exist_ok=True)

    cv2.imwrite(str(out_dir / f'{stem}_scan_residual.png'), residual_clean)
    cv2.imwrite(str(out_dir / f'{stem}_merged_lines.png'),
                render_lines(img, h_lines, v_lines))

    # Rectangles drawn in green on the schematic — primary visual output.
    rects_vis = img.copy()
    for r in rects:
        if not r.get('accepted', True):
            continue
        x0, y0, x1, y1 = r['bbox']
        cv2.rectangle(rects_vis, (x0, y0), (x1, y1), (0, 200, 0), 6)
    cv2.imwrite(str(out_dir / f'{stem}_rectangles.png'), rects_vis)

    (out_dir / f'{stem}_merged_lines.json').write_text(json.dumps({
        'sheet': stem,
        'h_format': '[x0, x1, y, length]',
        'v_format': '[x, y0, y1, length]',
        'h_lines': sorted(
            [[int(x0), int(x1), int(y), int(x1 - x0)]
             for (x0, x1, y) in h_lines],
            key=lambda r: -r[3]),
        'v_lines': sorted(
            [[int(x), int(y0), int(y1), int(y1 - y0)]
             for (x, y0, y1) in v_lines],
            key=lambda r: -r[3]),
        'glyph_boxes': [[int(x), int(y), int(w), int(h)]
                        for (x, y, w, h) in glyph_boxes],
    }, indent=2))

    (out_dir / f'{stem}_rectangles.json').write_text(json.dumps({
        'sheet': stem,
        'lines': {'h': len(h_lines), 'v': len(v_lines)},
        'rectangles': rects,
    }, indent=2))
    print(f'\nSaved: {out_dir}/')


if __name__ == '__main__':
    main()
