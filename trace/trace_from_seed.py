#!/usr/bin/env python3
"""
Wire tracer with locked (gap-aware) sensors, slope-lock, and full rule set.

Uses sensors that only count dark pixels CONNECTED to the locked crosshair
position. Neighbor wires that fall within scan range but aren't directly
connected to our wire are discarded — this is what makes the tight Z
junction between L1/L2/L3 at the boundary line navigable.

Sensor primitives:
  locked_scan(binary, cx, cy, orient, wire_radius=7)
    Returns width/on_wire/dark_center for the connected dark cluster
    around (cx, cy). Stops at gaps — ignores pixels not touching our cluster.

  locked_arm(binary, cx, cy, direction, arm_start=14, arm_end=20)
    Counts dark pixels in the arm direction only if contiguously connected.
    A gap ends counting — disconnected pixels belong to a different wire.

  detect_fuse_body(binary, cx, cy, orient, radius=25)
    Recognizes a fuse outline (two narrow symmetric vertical clusters
    straddling the wire) so we can pass through without committing.

Rule set:
  1. Slope lock from first 20 steps
  2. Dot junctions (20px dot >= 97% + 26px quadrant >= 25%)
  3. Cable labels (short symmetric bump, not both arms)
  4. Switch blades (bump w/no arms + post-bump dark-center drift)
  5. Coil noise filter (suppress blade in CT coils)
  6. Fuse pass-through (skip over symbol bodies)
  7. Forward commit (5 dead steps → circle-guided mode) — NOT while in
     a bump or drift watch, so we don't short-circuit blade detection
  8. Corners (single-arm + 100px probe), with locked re-seed
  9. T-termination (both arms)

Usage:
    python3 trace_from_seed.py --seed L1_top
    python3 trace_from_seed.py --seed L2_bot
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

# Blade rules
BLADE_BUMP_MIN = 5
BLADE_DRIFT_WINDOW = 30
BLADE_DRIFT_MIN = 3
# A real knife-switch blade is a slanted line; locked_scan's dark_center
# walks it gradually — sheet 10/101's real blades show drift=3 over
# elapsed=6 steps (~0.5 px/step).  A single-step jump caused by the wire
# entering a hollow-ring dot or terminal symbol can produce drift=10 in
# 1 step (~10 px/step).  Cap the rate at ~6× the observed real-blade
# rate to reject discontinuous spikes.
BLADE_MAX_DRIFT_RATE = 3.0   # px per step

# Hollow-ring dots / terminal symbols (e.g. screw terminals on sheet
# 11/8 L3 column) have an outer ring of dark pixels with light interior.
# is_real_dot's quadrant check correctly identifies them, but dot_val's
# 20-px circle fill stays around 0.85-0.90 — never crossing the dot
# handler's 0.97 threshold.  When a width bump exits inside one of
# these symbols, locked_scan's dark_center wobbles between ring-arc
# centroids and triggers a false drift event.
#
# Suppress blade firing when:
#   (a) is_real_dot is True at the current step — already inside a dot
#   (b) is_real_dot becomes True within BLADE_DOT_LOOKAHEAD px ahead —
#       the trace is just entering a dot and the wobble is approach noise
BLADE_DOT_LOOKAHEAD = 15     # px to peek ahead for real-dot signature

# Coil noise filter: if we've seen multiple bumps in a short span,
# suppress blade drift-watch — we're passing through a coil.
COIL_BUMP_COUNT = 2       # 2+ bumps in window = coil zone
COIL_BUMP_WINDOW = 60     # steps over which to count bumps
COIL_SUPPRESS_STEPS = 200  # after coil detected, suppress blade for N steps

# Locked sensor defaults
WIRE_RADIUS = 7      # half-width of the locked scan window
ARM_START = 14       # arm samples start at this distance from center
ARM_END = 20         # and end at this distance

# Dashed-wire mode (enabled per-seed via allow_dashed=True).
# When the forward sensor is dark-count-zero at the current step, we
# peek this many pixels further ahead. If any dark pixel is on the
# wire line within that range, the wire is still "alive" (we're just
# inside a dash-gap) — don't count this as a dead step. User measured
# the largest real gap on a dashed wire to be ~40 px, so 50 gives
# enough margin for normal dashes without leaping across unrelated
# features (like a 20-px gap in a bus that hosts a ground symbol).
DASHED_FWD_LOOKAHEAD = 40

# Knife-switch pass-through — wire enters a switch symbol, has a gap
# where the diagonal blade is drawn, then resumes on the other side.
# Signature per the FDS1 trace on sheet 101:
#   terminal pad (width ~14) → diagonal dark (short arms fire) →
#   ~50-px gap (on_wire=False) → terminal pad → clean wire
# Gap typically 30-70 px; we allow 20-80 for slack.
KNIFE_SWITCH_GAP_MIN = 20
KNIFE_SWITCH_GAP_MAX = 80
KNIFE_SWITCH_RESUME_TOL = 10   # wire may resume up to this many px off-axis
KNIFE_SWITCH_PERP_WIN = 10     # perpendicular tolerance when looking ahead

# T-junction sustained-signal rule:
#   Both perpendicular arms must show CONNECTED dark pixels reaching at
#   least T_ARM_LEN_MIN px outward from the wire body, and the signal
#   must persist for T_STREAK_MIN consecutive steps.  Forward must be
#   dead (wire ends).  Together this rejects single-step noise spikes
#   (label glyphs, stray dark pixels) and passthrough busbars (where
#   fwd is alive).
T_STREAK_MIN  = 3        # consecutive steps with both arms saturated
T_ARM_LEN_MIN = 30       # min connected perpendicular dark from wire


# =============================================================================
# Locked sensor primitives
# =============================================================================

def locked_scan(binary, cx, cy, orient, wire_radius=WIRE_RADIUS):
    """
    Measure wire width and center using only the dark cluster CONNECTED
    to the locked position (cx, cy).

    Returns dict:
        'width': connected cluster width in pixels (0 if gap or not on wire)
        'on_wire': True if locked center is on a dark pixel
        'dark_center': position of the cluster midpoint (for blade drift)
        'left_ext': extent to the left of center (V orient) or up (H)
        'right_ext': extent to the right of center (V orient) or down (H)
    """
    H, W = binary.shape
    # Bounds safety — a trace walking right off the image edge can pass
    # (cx, cy) that's one past the valid index. Treat it as off-wire
    # instead of crashing the IndexError.
    if not (0 <= cx < W and 0 <= cy < H):
        return {'width': 0, 'on_wire': False, 'dark_center': None,
                'left_ext': 0, 'right_ext': 0}
    if orient == 'V':
        lo = max(0, cx - wire_radius)
        hi = min(W, cx + wire_radius + 1)
        row = binary[cy, lo:hi].astype(bool)
        center_idx = cx - lo
    else:
        lo = max(0, cy - wire_radius)
        hi = min(H, cy + wire_radius + 1)
        row = binary[lo:hi, cx].astype(bool)
        center_idx = cy - lo

    if not np.any(row):
        return {'width': 0, 'on_wire': False, 'dark_center': None,
                'left_ext': 0, 'right_ext': 0}

    n = len(row)

    # Find the connected cluster around center_idx
    if row[center_idx]:
        # On wire — expand left and right until gap
        left = center_idx
        while left > 0 and row[left - 1]:
            left -= 1
        right = center_idx
        while right < n - 1 and row[right + 1]:
            right += 1
        on_wire = True
    else:
        # Off wire — find nearest connected cluster (for drift tracking)
        nearest = None
        for d in range(1, wire_radius + 1):
            li = center_idx - d
            ri = center_idx + d
            if li >= 0 and row[li]:
                nearest = li
                break
            if ri < n and row[ri]:
                nearest = ri
                break
        if nearest is None:
            return {'width': 0, 'on_wire': False, 'dark_center': None,
                    'left_ext': 0, 'right_ext': 0}
        left = nearest
        while left > 0 and row[left - 1]:
            left -= 1
        right = nearest
        while right < n - 1 and row[right + 1]:
            right += 1
        on_wire = False

    width = right - left + 1
    cluster_mid = (left + right) // 2
    dark_center = lo + cluster_mid

    return {
        'width': width,
        'on_wire': on_wire,
        'dark_center': dark_center,
        'left_ext': center_idx - left,
        'right_ext': right - center_idx,
    }


def detect_fuse_body(binary, cx, cy, orient, radius=25):
    """
    When locked_scan reports off_wire, check if we're inside a fuse body.
    A fuse body has a hollow rectangular outline — two narrow vertical/horizontal
    clusters straddling the wire centerline.

    Returns True if signature matches: exactly two clusters, each narrow (<=8px),
    placed symmetrically (~10-18px from center), with a gap in the middle.
    """
    H, W = binary.shape
    if orient == 'V':
        lo = max(0, cx - radius)
        hi = min(W, cx + radius + 1)
        row = binary[cy, lo:hi].astype(bool)
        center_idx = cx - lo
    else:
        lo = max(0, cy - radius)
        hi = min(H, cy + radius + 1)
        row = binary[lo:hi, cx].astype(bool)
        center_idx = cy - lo

    if not np.any(row):
        return False

    # Find clusters
    clusters = []
    in_c = False
    cs = 0
    for i, v in enumerate(row):
        if v and not in_c:
            cs = i
            in_c = True
        elif not v and in_c:
            clusters.append((cs, i - 1))
            in_c = False
    if in_c:
        clusters.append((cs, len(row) - 1))

    if len(clusters) != 2:
        return False

    (l1, l2), (r1, r2) = clusters
    lw = l2 - l1 + 1
    rw = r2 - r1 + 1
    # Each side narrow (outline lines, not solid bodies)
    if lw > 8 or rw > 8:
        return False
    # Gap between them must straddle center
    if l2 >= center_idx or r1 <= center_idx:
        return False
    # Roughly symmetric about center (within 5 px)
    left_off = center_idx - (l1 + l2) // 2
    right_off = (r1 + r2) // 2 - center_idx
    if abs(left_off - right_off) > 5:
        return False
    # Both sides within expected range (10-18 px from center)
    if not (8 <= left_off <= 20 and 8 <= right_off <= 20):
        return False
    return True


def detect_knife_switch(binary, cx, cy, direction,
                        gap_min=KNIFE_SWITCH_GAP_MIN,
                        gap_max=KNIFE_SWITCH_GAP_MAX,
                        perp_win=KNIFE_SWITCH_PERP_WIN):
    """
    When the forward sensor has died (wire appears to end), check whether
    it's actually a knife-switch gap — a 20-80 px dead-zone followed by
    the wire resuming on the same axis.

    Starting from (cx, cy), walks forward in `direction` counting empty
    rows/cols. Returns (resume_x, resume_y) — a point on the resumed wire
    a few pixels past the gap — if the gap is in the switch size range
    AND the wire resumes. Returns None otherwise.

    perp_win controls how much perpendicular tolerance we give the scan
    (wire may shift a few px sideways through the switch symbol).
    """
    H, W = binary.shape
    dx = DIR_DX[direction]
    dy = DIR_DY[direction]
    gap_length = 0

    for d in range(1, gap_max + 10 + 1):
        nx = cx + dx * d
        ny = cy + dy * d
        if not (0 <= nx < W and 0 <= ny < H):
            return None
        if dy != 0:   # vertical travel → scan a horizontal row
            lo = max(0, nx - perp_win)
            hi = min(W, nx + perp_win + 1)
            has_dark = bool(np.any(binary[ny, lo:hi] > 0))
        else:          # horizontal travel → scan a vertical column
            lo = max(0, ny - perp_win)
            hi = min(H, ny + perp_win + 1)
            has_dark = bool(np.any(binary[lo:hi, nx] > 0))

        if not has_dark:
            gap_length += 1
            if gap_length > gap_max:
                return None   # gap too long to be a switch
        else:
            if gap_length >= gap_min:
                # Valid switch signature. Resume a few pixels into the
                # wire so the tracer lands past any remaining diagonal.
                return (nx + dx * 3, ny + dy * 3)
            elif gap_length > 0:
                return None   # gap too short
    return None


def forward_dash_exists(binary, cx, cy, direction, max_dist=DASHED_FWD_LOOKAHEAD, scan=5):
    """
    Dashed-wire lookahead. Starting from (cx, cy) scan forward up to
    max_dist pixels in `direction`. At each step peek a small perpendicular
    window (± scan) for any dark pixel. Returns True if a dash is found
    anywhere in the lookahead range.

    Used only when `allow_dashed=True` and the normal forward sensor is
    silent. If a dash exists within the lookahead, we're just inside a
    dash-gap, not at wire end — don't count this as a dead step.
    """
    H, W = binary.shape
    dx = DIR_DX[direction]
    dy = DIR_DY[direction]
    for d in range(ARM_END + 1, max_dist + 1):
        nx = cx + dx * d
        ny = cy + dy * d
        if not (0 <= nx < W and 0 <= ny < H):
            return False
        if dy != 0:
            lo = max(0, nx - scan)
            hi = min(W, nx + scan + 1)
            if np.any(binary[ny, lo:hi] > 0):
                return True
        else:
            lo = max(0, ny - scan)
            hi = min(H, ny + scan + 1)
            if np.any(binary[lo:hi, nx] > 0):
                return True
    return False


def locked_arm(binary, cx, cy, direction, arm_start=ARM_START, arm_end=ARM_END):
    """
    Sample an arm from (cx, cy) in `direction`. Count only dark pixels
    that are contiguously connected from the first dark pixel hit.
    A gap ends counting — dark pixels past the gap belong to another wire.

    Returns (fill_ratio, first_dark_dist, broke)
        fill_ratio: fraction of arm positions that were connected dark
        first_dark_dist: distance of first dark pixel (None if none)
        broke: True if there was a gap-then-dark break
    """
    H, W = binary.shape
    dx = DIR_DX[direction]
    dy = DIR_DY[direction]
    first_dark = None
    last_connected = None
    dark_count = 0
    total = 0
    broke = False
    for d in range(arm_start, arm_end + 1):
        nx = cx + dx * d
        ny = cy + dy * d
        if not (0 <= nx < W and 0 <= ny < H):
            break
        total += 1
        is_dark = binary[ny, nx] > 0
        if is_dark:
            if first_dark is None:
                first_dark = d
                last_connected = d
                dark_count = 1
            elif d == last_connected + 1:
                last_connected = d
                dark_count += 1
            else:
                broke = True
                # Disconnected — do NOT count this pixel
    ratio = dark_count / total if total > 0 else 0.0
    return ratio, first_dark, broke


def dot_within_reach(ch, binary, cx, cy, direction, max_dist=BLADE_DOT_LOOKAHEAD):
    """
    Probe ahead from (cx, cy) in `direction` and return True if a real
    dot (passing is_real_dot's 26-px quadrant check) is found within
    `max_dist` pixels.  Includes the current position (d=0) so a dot
    we're already standing in counts.

    Used to suppress blade detection: if a slanted-line drift signature
    appears just as we're about to enter (or are inside) a real dot,
    the "drift" is actually locked_scan tracking different cluster
    centroids in the dot's pixel blob — not a real knife-switch blade.
    """
    H, W = binary.shape
    dx = DIR_DX[direction]
    dy = DIR_DY[direction]
    for d in range(0, max_dist + 1):
        nx = cx + dx * d
        ny = cy + dy * d
        if not (0 <= nx < W and 0 <= ny < H):
            return False
        if ch.is_real_dot(binary, nx, ny):
            return True
    return False


def ring_perimeter_fill(binary, cx, cy, r_inner=8, r_outer=11):
    """Dark fraction in an annulus from r_inner to r_outer (perimeter
    of a circle of radius ~10).  Ignores the central disk and outside.

    Catches both solid dots and hollow ring terminals: in both cases
    the outer ring of pixels is dark.  A hollow ring's light interior
    doesn't appear in this region; a solid dot's interior is also not
    sampled.  Diagnostic-tuned threshold for real rings: >= 0.80.
    """
    H, W = binary.shape
    total = 0
    dark = 0
    inner_sq = r_inner * r_inner
    outer_sq = r_outer * r_outer
    for dy in range(-r_outer, r_outer + 1):
        for dx in range(-r_outer, r_outer + 1):
            d2 = dx * dx + dy * dy
            if d2 < inner_sq or d2 > outer_sq:
                continue
            ny, nx = cy + dy, cx + dx
            if 0 <= nx < W and 0 <= ny < H:
                total += 1
                if binary[ny, nx] > 0:
                    dark += 1
    return dark / total if total > 0 else 0.0


def perim_8way_dark(binary, cx, cy, r=10):
    """Count of 8 perimeter samples (every 45 deg around radius r) that
    are dark.  Returns 0..8.  A clean ring shows >= 7/8 (rare to miss
    one sample to anti-aliasing).  This is a coarse continuity check
    complementing ring_perimeter_fill's density measurement.
    """
    H, W = binary.shape
    s = 0
    for theta_deg in (0, 45, 90, 135, 180, 225, 270, 315):
        theta = np.deg2rad(theta_deg)
        nx = int(round(cx + r * np.cos(theta)))
        ny = int(round(cy + r * np.sin(theta)))
        if 0 <= nx < W and 0 <= ny < H:
            if binary[ny, nx] > 0:
                s += 1
    return s


# Multi-scale hollow ring radii — schematics use rings of varying sizes:
#   r=10 catches medium rings (16-22 px diameter, e.g. terminal hinges)
#   r=12 catches larger hollow rings (22-28 px, e.g. MSP33 lower dots)
# Add more entries if larger or smaller rings appear.  Each entry is
# (r, r_inner, r_outer) — the annulus straddles the outline.
HOLLOW_RING_RADII = ((10, 8, 11), (12, 10, 14))


def is_hollow_ring(binary, cx, cy, fill_thresh=0.80, perim8_thresh=7):
    """Multi-scale hollow-ring detector.  Returns True if ANY of the
    HOLLOW_RING_RADII has annulus dark fraction >= fill_thresh AND at
    least perim8_thresh of 8 perimeter samples are dark at that radius.

    Used by the dot handler to recognize hollow ring terminals at
    different schematic sizes.
    """
    for r, r_in, r_out in HOLLOW_RING_RADII:
        fill = ring_perimeter_fill(binary, cx, cy, r_inner=r_in, r_outer=r_out)
        if fill < fill_thresh:
            continue
        if perim_8way_dark(binary, cx, cy, r=r) >= perim8_thresh:
            return True
    return False


def connected_arm_length(binary, cx, cy, direction, max_dist=60):
    """
    Walk perpendicular from the wire body at (cx, cy) outward in
    `direction` and count CONTIGUOUS dark pixels.  The first white
    pixel stops the count.

    Unlike `locked_arm`, which samples a fixed 14-20 px range and can
    fire on text strokes separated from the wire by white space, this
    measures the actual extent of a perpendicular feature CONNECTED
    to our wire.  On clean schematic prints, any 1-px gap between the
    wire and a dark feature means that feature belongs to a different
    structure (label, neighbor wire) — we treat it as noise.

    Returns the length of the connected dark run (0 if (cx,cy) itself
    is not dark, or if the very first step away from center is white).
    """
    H, W = binary.shape
    dx = DIR_DX[direction]
    dy = DIR_DY[direction]
    for d in range(1, max_dist + 1):
        nx = cx + dx * d
        ny = cy + dy * d
        if not (0 <= nx < W and 0 <= ny < H):
            return d - 1
        if binary[ny, nx] == 0:
            return d - 1
    return max_dist


# =============================================================================
# Diagonal-follow — last-chance rescue before dead_end
# =============================================================================
#
# On schematics, vertical wires often meet a horizontal bus via a short
# slanted leg (e.g. a 45° tap at each wire's termination into a busbar).
# The locked_scan stays glued to the vertical column and dead-ends at
# the leg's base. Before emitting dead_end we look ahead for a slanted
# run of dark pixels and, if the slope is consistent and the run is
# long enough, walk the diagonal. If the diagonal ends at a long
# horizontal/vertical bar we record a clean T_terminate; otherwise we
# record what we found and stop.
#
# Intentionally conservative:
#   - Minimum 10 slanted pixels required before committing
#   - Slope must be consistent to ±2 px across the whole run
#   - Absolute slope (dx/dy or dy/dx) in [0.3, 3.0] — not a horizontal
#     corner, not a vertical drift
#   - Only activated from dead_end sites, after the normal trace has
#     exhausted its forward/arm/corner logic

DIAG_MIN_RUN = 10
DIAG_MAX_SCAN = 60       # how far to look ahead for slanted pixels
DIAG_MAX_WALK = 120      # how far to walk along the diagonal once found
DIAG_SEARCH_RADIUS = 20  # per-row/col lateral search window
DIAG_BAR_LEN = 40        # a row/col this many dark px wide counts as a bus

# Kink-junction dot emission (used when a vertical trace T_terminates
# against a horizontal busbar with substantial extent on both sides —
# the wire-to-bus joint is a 3-way junction, recorded as a dot so
# pass-2 can seed perpendicular traces from it).
KINK_BUS_MIN_EXT = 100   # min dark px on EACH side at the bus row
KINK_BUS_MAX_GAP = 30    # px of light allowed within the extent walk
                          # (skips the wire-column gap at the kink)
KINK_BUS_SCAN = 200      # max px to scan in each direction
KINK_BUS_ROW_SEARCH = 3   # ± rows from current iy to find the bus body
                          # (trace often stops at antialiased edge)


def kink_bus_extent(binary, cx, cy, dx_dir, max_dist=KINK_BUS_SCAN,
                    max_gap=KINK_BUS_MAX_GAP):
    """Count dark pixels in row cy walking dx_dir, allowing brief light
    gaps up to max_gap (skips the wire-column gap at a kink).  Returns
    the contiguous dark count up to the first sustained gap.
    """
    H, W = binary.shape
    if not (0 <= cy < H):
        return 0
    cnt = 0
    gap = 0
    for d in range(1, max_dist + 1):
        nx = cx + dx_dir * d
        if not (0 <= nx < W):
            break
        if binary[cy, nx]:
            cnt += 1
            gap = 0
        else:
            gap += 1
            if gap > max_gap:
                break
    return cnt


def find_kink_bus_row(binary, ix, iy, orient,
                      row_search=KINK_BUS_ROW_SEARCH):
    """When a vertical trace stops near a horizontal bus, the threshold-
    binary's actual dark rows may be 1-3 px away from the trace's iy
    (the trace often halts at the antialiased edge).  Scan ±row_search
    rows perpendicular to the trace, return (bus_iy, l_ext, r_ext) for
    the row with the largest combined extent — that's the bus body.
    Only operates for vertical traces (orient == 'V').  Returns None
    if no row qualifies (l_ext + r_ext == 0 everywhere).
    """
    if orient != 'V':
        return None
    H, W = binary.shape
    best = None
    best_sum = -1
    for dyo in (0, 1, -1, 2, -2, 3, -3):
        yy = iy + dyo
        if not (0 <= yy < H):
            continue
        if abs(dyo) > row_search:
            continue
        l = kink_bus_extent(binary, ix, yy, -1)
        r = kink_bus_extent(binary, ix, yy, +1)
        if l + r > best_sum:
            best_sum = l + r
            best = (yy, l, r)
    return best


def _row_dark_run(binary, y, cx, radius=DIAG_SEARCH_RADIUS):
    """Return x of dark pixel cluster nearest to cx at row y, or None."""
    H, W = binary.shape
    if not (0 <= y < H):
        return None
    lo = max(0, cx - radius)
    hi = min(W, cx + radius + 1)
    row = binary[y, lo:hi] > 0
    if not row.any():
        return None
    idxs = row.nonzero()[0]
    # Cluster midpoint closest to cx
    return lo + int(np.round(idxs.mean()))


def _col_dark_run(binary, x, cy, radius=DIAG_SEARCH_RADIUS):
    """Return y of dark pixel cluster nearest to cy at col x, or None."""
    H, W = binary.shape
    if not (0 <= x < W):
        return None
    lo = max(0, cy - radius)
    hi = min(H, cy + radius + 1)
    col = binary[lo:hi, x] > 0
    if not col.any():
        return None
    idxs = col.nonzero()[0]
    return lo + int(np.round(idxs.mean()))


def _is_bar_row(binary, y, cx, min_len=DIAG_BAR_LEN, search=80):
    """True if row y has a continuous dark run of min_len near x=cx."""
    H, W = binary.shape
    if not (0 <= y < H):
        return False
    lo = max(0, cx - search); hi = min(W, cx + search + 1)
    row = binary[y, lo:hi] > 0
    run = 0; best = 0
    for v in row:
        if v:
            run += 1
            if run > best: best = run
        else:
            run = 0
    return best >= min_len


def _is_bar_col(binary, x, cy, min_len=DIAG_BAR_LEN, search=80):
    """True if col x has a continuous dark run of min_len near y=cy."""
    H, W = binary.shape
    if not (0 <= x < W):
        return False
    lo = max(0, cy - search); hi = min(H, cy + search + 1)
    col = binary[lo:hi, x] > 0
    run = 0; best = 0
    for v in col:
        if v:
            run += 1
            if run > best: best = run
        else:
            run = 0
    return best >= min_len


def follow_diagonal(binary, ix, iy, direction):
    """
    After a dead_end on (ix, iy) walking `direction`, look for a
    consistently slanted wire leg and follow it until it either ends
    or meets a bus (long orthogonal bar).

    Returns (pts, end_event) where:
      pts: list of (x, y) points along the diagonal (or [] if none)
      end_event: None, 'T_terminate', 'dead_end', or 'diagonal'

    Only walks for vertical (up/down) or horizontal (left/right)
    initial directions — which covers every trace start orientation.
    """
    H, W = binary.shape

    if direction in ('up', 'down'):
        dy = -1 if direction == 'up' else 1
        # Sample one row at a time. After DIAG_MIN_RUN samples, fit and
        # reject any further sample whose residual against the running
        # fit exceeds 3 px — that kills bus-horizontal samples that
        # would otherwise pollute the slope estimate.
        samples = []
        cur_slope = None
        cur_intercept = None
        for k in range(1, DIAG_MAX_SCAN + 1):
            ny = iy + dy * k
            xk = _row_dark_run(binary, ny, ix)
            if xk is None:
                break
            if cur_slope is not None:
                predicted_x = cur_slope * ny + cur_intercept
                if abs(xk - predicted_x) > 3:
                    break
            samples.append((xk, ny))
            if len(samples) >= DIAG_MIN_RUN:
                xs_ = np.array([s[0] for s in samples], dtype=float)
                ys_ = np.array([s[1] for s in samples], dtype=float)
                if ys_.std() > 1e-6:
                    cur_slope, cur_intercept = np.polyfit(ys_, xs_, 1)
        if len(samples) < DIAG_MIN_RUN:
            return [], None
        # Final fit on accepted samples
        xs = np.array([s[0] for s in samples], dtype=float)
        ys = np.array([s[1] for s in samples], dtype=float)
        if ys.std() < 1e-6:
            return [], None
        slope = np.polyfit(ys, xs, 1)
        dxdy = slope[0]
        residuals = xs - (slope[0] * ys + slope[1])
        if float(np.max(np.abs(residuals))) > 2.5:
            return [], None
        if not (0.3 <= abs(dxdy) <= 3.0):
            return [], None
        # Walk along the fitted line from (ix, iy) in the direction of
        # decreasing y (for 'up') or increasing y (for 'down'), one row
        # at a time, pulling the nearest dark cluster each step.
        pts = [(ix, iy)]
        cur_x = float(ix)
        cur_y = iy
        for _ in range(DIAG_MAX_WALK):
            cur_y += dy
            cur_x += dxdy * dy  # step one row, shift by fitted slope
            xr = _row_dark_run(binary, cur_y, int(round(cur_x)), radius=6)
            if xr is None:
                return pts, 'dead_end'
            pts.append((xr, cur_y))
            if _is_bar_row(binary, cur_y, xr):
                return pts, 'T_terminate'
        return pts, 'diagonal'

    if direction in ('left', 'right'):
        dx = -1 if direction == 'left' else 1
        samples = []
        cur_slope = None
        cur_intercept = None
        for k in range(1, DIAG_MAX_SCAN + 1):
            nx = ix + dx * k
            yk = _col_dark_run(binary, nx, iy)
            if yk is None:
                break
            if cur_slope is not None:
                predicted_y = cur_slope * nx + cur_intercept
                if abs(yk - predicted_y) > 3:
                    break
            samples.append((nx, yk))
            if len(samples) >= DIAG_MIN_RUN:
                xs_ = np.array([s[0] for s in samples], dtype=float)
                ys_ = np.array([s[1] for s in samples], dtype=float)
                if xs_.std() > 1e-6:
                    cur_slope, cur_intercept = np.polyfit(xs_, ys_, 1)
        if len(samples) < DIAG_MIN_RUN:
            return [], None
        xs = np.array([s[0] for s in samples], dtype=float)
        ys = np.array([s[1] for s in samples], dtype=float)
        if xs.std() < 1e-6:
            return [], None
        slope = np.polyfit(xs, ys, 1)
        dydx = slope[0]
        residuals = ys - (slope[0] * xs + slope[1])
        if float(np.max(np.abs(residuals))) > 2.5:
            return [], None
        if not (0.3 <= abs(dydx) <= 3.0):
            return [], None
        pts = [(ix, iy)]
        cur_x = ix
        cur_y = float(iy)
        for _ in range(DIAG_MAX_WALK):
            cur_x += dx
            cur_y += dydx * dx
            yr = _col_dark_run(binary, cur_x, int(round(cur_y)), radius=6)
            if yr is None:
                return pts, 'dead_end'
            pts.append((cur_x, yr))
            if _is_bar_col(binary, cur_x, yr):
                return pts, 'T_terminate'
        return pts, 'diagonal'

    return [], None


# =============================================================================
# Main trace function — same rules as trace_from_seed, new sensors
# =============================================================================

def trace_slope(binary, start_x, start_y, direction, ch, label='',
                allow_dashed=False, short_arm=False, mute_zones=None,
                max_steps=50000):
    """
    Slope-locked trace using locked_scan/locked_arm sensors.
    Returns (paths, events, branches).

    allow_dashed: when True, the trace tolerates gaps in the wire up to
      DASHED_MAX_GAP pixels before triggering forward-commit, and skips
      the 100px probe_path stub-check at corners. This lets PE (ground)
      seeds follow dashed ground wires. Other seeds should leave it False.

    short_arm: when True, a supplementary close-range arm sensor (3-10 px
      perpendicular) runs alongside the normal arm (14-20 px). This lets
      CT-style traces detect corners whose perpendicular wire sits closer
      than the 14 px arm dead-zone. Risks false corners on other traces
      (picks up component bodies, labels, coils) so opt-in per seed.

    mute_zones: optional list of (x_lo, x_hi, y_lo, y_hi) rectangles.
      When the walking position falls inside any zone, corner and dot
      event emission is suppressed. Used to silence false-positive
      width-bumps from letter strokes inside dense-label regions.
      Outside the zones the trace behaves normally. The trace still
      walks forward on its locked slope through the zone; this does
      not change dead_end, T_terminate, diagonal, fuse, or blade
      detection.
    """
    mute_zones = mute_zones or []
    H, W = binary.shape
    x, y = float(start_x), float(start_y)
    orient = ORIENT[direction]
    dx_s, dy_s = DIR_DX[direction], DIR_DY[direction]

    # Phase 0: detect a truncated wire-edge seed and step forward off it.
    # When the seed lands on the very last row/column where the wire is
    # drawn (1 px shorter than the wire's body, or shifted half a pixel
    # by anti-aliasing), `locked_scan` at the seed returns a different
    # width and dark_center than the wire above/below it.  That ±1 px
    # error at sample 0 would flow into slope-lock as a fake 0.05 px/
    # step slope and walk the trace off a 5 px wire over ~75 steps.
    #
    # Compare the seed's locked_scan reading to a step 2 px in the
    # trace direction.  Only snap forward if we detect a real edge —
    # different width AND the wire is centered slightly differently.
    # If the seed is already on the clean wire body, nothing changes.
    seed_loc = locked_scan(binary, int(x), int(y), orient, wire_radius=5)
    probe_ix = int(x) + dx_s * 2
    probe_iy = int(y) + dy_s * 2
    if (0 <= probe_ix < W and 0 <= probe_iy < H
            and seed_loc['on_wire'] and seed_loc['dark_center'] is not None):
        probe_loc = locked_scan(binary, probe_ix, probe_iy, orient, wire_radius=5)
        if (probe_loc['on_wire']
                and probe_loc['dark_center'] is not None
                and probe_loc['width'] > seed_loc['width']
                and probe_loc['dark_center'] != seed_loc['dark_center']):
            # Seed is on a truncated edge.  Snap to the probe's center
            # AND advance the start position 2 px so slope-lock samples
            # the wire body, not the noisy edge.
            if orient == 'V':
                x = float(probe_loc['dark_center'])
                y = float(probe_iy)
            else:
                y = float(probe_loc['dark_center'])
                x = float(probe_ix)

    # Phase 1: slope from first 20 steps using tight scan
    centers = []
    ix, iy = int(x), int(y)
    for _ in range(20):
        loc = locked_scan(binary, ix, iy, orient, wire_radius=5)
        if loc['on_wire'] and loc['dark_center'] is not None:
            if orient == 'V':
                centers.append((float(loc['dark_center']), float(iy)))
                ix = loc['dark_center']
            else:
                centers.append((float(ix), float(loc['dark_center'])))
                iy = loc['dark_center']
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

    # State
    fwd_dead_count = 0
    committed = False
    max_left = max_right = 0.0
    max_left_pos = max_right_pos = None   # where each peak was recorded
    drift_positions = []
    in_dot = False
    dot_arms_seen = set()
    dot_arms_real = set()
    clean_steps = 0
    width_baseline = 6
    width_samples = []

    # Bump state (for label/blade detection)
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

    # Coil noise suppression — track recent bump-end steps
    recent_bump_ends = []
    coil_suppress_until = -1

    # Fuse pass-through state
    in_fuse = False
    fuse_start_step = 0

    # Knife-switch pass-through state
    in_switch = False
    switch_exit_xy = None     # (x, y) of the wire resumption on the other side

    # Sustained-T accumulator: counts consecutive steps where both
    # perpendicular sides have CONNECTED dark runs reaching at least
    # T_ARM_LEN_MIN px from the wire.  Reset to 0 on any step that
    # doesn't satisfy the connectivity threshold.
    both_arm_streak = 0

    last_pos = (-1, -1)
    stall_count = 0
    for step in range(max_steps):
        ix, iy = int(round(x)), int(round(y))
        # Stall detection (safety)
        if (ix, iy) == last_pos:
            stall_count += 1
            if stall_count > 50:
                events.append({'type': 'stall', 'x': ix, 'y': iy, 'step': step})
                break
        else:
            stall_count = 0
            last_pos = (ix, iy)
        if not (0 <= ix < W and 0 <= iy < H):
            events.append({'type': 'boundary', 'step': step})
            break

        # Density-zone mute: true when (ix,iy) is inside any dense
        # label region.  Corners and dot-junction events are suppressed
        # here because width-bumps and fills inside text zones are
        # almost always letter strokes from neighbour labels, not real
        # wire features.  Forward commit, dead_end, diagonal, fuse and
        # blade detection all still operate normally.
        muted = any(xl <= ix <= xh and yl <= iy <= yh
                    for (xl, xh, yl, yh) in mute_zones)

        # === SENSORS ===
        loc = locked_scan(binary, ix, iy, orient, wire_radius=WIRE_RADIUS)
        width = loc['width']
        le = loc['left_ext']
        re = loc['right_ext']
        dark_center = loc['dark_center']
        on_wire = loc['on_wire']

        # Forward arm: locked, in direction of travel
        fwd_ratio, _, _ = locked_arm(binary, ix, iy, direction)
        fwd = fwd_ratio

        p1, p2 = PERPS[direction]
        left_ratio, _, _ = locked_arm(binary, ix, iy, p1)
        right_ratio, _, _ = locked_arm(binary, ix, iy, p2)
        left_arm = left_ratio
        right_arm = right_ratio

        # Short-range perpendicular arms — opt-in per trace (short_arm=True)
        # for traces whose expected corner has a close perpendicular wire.
        if short_arm:
            sl, _, _ = locked_arm(binary, ix, iy, p1, arm_start=3, arm_end=10)
            sr, _, _ = locked_arm(binary, ix, iy, p2, arm_start=3, arm_end=10)
            if sl > left_arm:
                left_arm = sl
            if sr > right_arm:
                right_arm = sr

        # Dot + circle still use the original Crosshair (they're connected by design)
        dot_val = ch.dot_fill(binary, ix, iy)
        circle = ch.circle_fill(binary, ix, iy)

        all_paths[-1].append((ix, iy))

        # === T-JUNCTION SUSTAINED-SIGNAL ACCUMULATOR ===
        # Build evidence for both perpendicular sides being CONNECTED to a
        # busbar.  Single-step noise spikes (text glyphs, stray dark pixels
        # at d=14-20) cannot accumulate because connected_arm_length
        # returns 0 for any feature separated from the wire by white space.
        # The streak resets the moment connectivity drops, so 3+ consecutive
        # connected steps is the unique signature of a fat busbar crossing.
        #
        # The streak is only USED as a T_terminate trigger inside the dot
        # handler below — that way a real dot must also be confirmed by
        # is_real_dot before terminating.  Passthrough busbars never fire
        # because their fwd sensor stays alive (wire continues through).
        if (left_arm >= 0.4 and right_arm >= 0.4
                and not in_fuse and not in_switch and not muted):
            l_len = connected_arm_length(binary, ix, iy, p1, max_dist=60)
            r_len = connected_arm_length(binary, ix, iy, p2, max_dist=60)
            if l_len >= T_ARM_LEN_MIN and r_len >= T_ARM_LEN_MIN:
                both_arm_streak += 1
            else:
                both_arm_streak = 0
        else:
            both_arm_streak = 0

        # === FUSE PASS-THROUGH ===
        # Locked sensor lost the wire AND wider scan reveals a fuse-body
        # signature (two narrow symmetric outline clusters straddling center).
        # Just walk forward through the body until locked picks up the wire.
        if not in_fuse and not on_wire and not in_dot:
            if detect_fuse_body(binary, ix, iy, orient):
                in_fuse = True
                fuse_start_step = step
                events.append({'type': 'fuse_enter', 'x': ix, 'y': iy, 'step': step})
                # Reset bump/drift state so we don't false-fire after exiting
                in_bump = False
                drift_watch = False
                fwd_dead_count = 0

        if in_fuse:
            # Try to exit: locked sensor recovered (back on a clean wire)
            if on_wire and 0 < width <= 8:
                in_fuse = False
                events.append({'type': 'fuse_exit', 'x': ix, 'y': iy, 'step': step})
                # Snap to dark center to recenter on the wire
                if dark_center is not None:
                    if orient == 'V':
                        x = float(dark_center)
                    else:
                        y = float(dark_center)
                # Reset committed state — we're back on a clean wire and
                # need fresh bump/blade detection on the post-fuse path.
                committed = False
                fwd_dead_count = 0
                max_left = max_right = 0.0
                width_samples = []
            else:
                # Safety: bail out if we've been in fuse too long (>120 px)
                if step - fuse_start_step > 120:
                    in_fuse = False
                    events.append({'type': 'fuse_giveup', 'x': ix, 'y': iy, 'step': step})
                else:
                    # Plow forward — no commit, no bump, no dot, no nothing
                    x += dx_s
                    y += dy_s
                    continue

        # === KNIFE-SWITCH PASS-THROUGH ===
        # Entry is triggered ONLY by a blade event (see the drift-watch
        # block further down). A blade event plus a valid gap+resume
        # pattern equals "the wire crosses a knife switch, keep going".
        # Speculative entry based on fwd dying + on_wire=False caught
        # too many unrelated features (CT internals, MPM1 internals,
        # etc.); we rely on the blade signature to confirm a real
        # switch.

        if in_switch:
            # Have we reached (or passed) the exit point?
            ex, ey = switch_exit_xy
            past_exit = False
            if direction == 'down':
                past_exit = iy >= ey
            elif direction == 'up':
                past_exit = iy <= ey
            elif direction == 'right':
                past_exit = ix >= ex
            elif direction == 'left':
                past_exit = ix <= ex
            if past_exit:
                in_switch = False
                switch_exit_xy = None
                events.append({'type': 'switch_exit', 'x': ix, 'y': iy, 'step': step})
                # Recenter on the resumed wire
                if dark_center is not None:
                    if orient == 'V':
                        x = float(dark_center)
                    else:
                        y = float(dark_center)
                committed = False
                fwd_dead_count = 0
                max_left = max_right = 0.0
                width_samples = []
            else:
                # Plow forward through the gap
                x += dx_s
                y += dy_s
                continue

        # Baseline update on clean wire
        if (not in_bump and not committed and 0 < width <= 8
                and left_arm == 0 and right_arm == 0 and fwd >= 0.8):
            width_samples.append(width)
            if len(width_samples) > 30:
                width_samples.pop(0)
            if len(width_samples) >= 10:
                width_baseline = int(np.median(width_samples))

        threshold = max(12, int(width_baseline * LABEL_MIN_WIDTH_RATIO))

        # === BLADE DRIFT WATCH ===
        if drift_watch:
            elapsed = step - drift_start_step
            if left_arm >= 0.4 or right_arm >= 0.4:
                drift_watch = False  # corner/crossing, not blade
            elif elapsed >= BLADE_DRIFT_WINDOW:
                # Timeout ALWAYS runs, even when off-wire (dark_center None).
                # Otherwise drift_watch gates off the forward-commit counter
                # indefinitely and the tracer marches across empty space
                # until it bumps into another wire (see T_V1_up bug).
                drift_watch = False
            elif dark_center is not None:
                drift = abs(dark_center - drift_start_center)
                drift_rate = drift / max(elapsed, 1)
                # Three gates against false-positive blades:
                #   (1) drift_rate cap — real blades slope ~0.5 px/step;
                #       hollow-ring dot wobble produces ~10 px/step spikes
                #   (2) is_real_dot at current step — already inside a dot
                #   (3) is_real_dot lookahead — entering a dot in the next
                #       few steps; the "drift" is approach-noise into the
                #       dot's pixel structure
                if (drift >= BLADE_DRIFT_MIN
                        and drift_rate <= BLADE_MAX_DRIFT_RATE
                        and not ch.is_real_dot(binary, ix, iy)
                        and not dot_within_reach(ch, binary, ix, iy, direction)):
                    events.append({
                        'type': 'blade',
                        'x': ix, 'y': iy,
                        'drift': drift,
                        'elapsed': elapsed,
                        'step': step,
                    })
                    # Blade signature reached — in practice these are
                    # knife switches (e.g. FDS1). Try to pass through to
                    # the wire on the other side of the switch gap. If a
                    # gap+resume pattern is found within KNIFE_SWITCH_GAP_MAX
                    # pixels ahead, enter switch-mode and keep tracing.
                    # Otherwise stop here as before.
                    resume = detect_knife_switch(binary, ix, iy, direction)
                    if resume is not None:
                        in_switch = True
                        switch_exit_xy = resume
                        events.append({
                            'type': 'switch_enter',
                            'x': ix, 'y': iy, 'step': step,
                        })
                        drift_watch = False
                        in_bump = False
                        fwd_dead_count = 0
                        # Fall through to continue the step; the in_switch
                        # branch above will handle forward motion next iter.
                    else:
                        break

        # === WIDTH BUMP DETECTION (labels + blade eligibility) ===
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
                    if (LABEL_MIN_STEPS <= bump_len <= LABEL_MAX_STEPS
                            and not bump_was_asymmetric
                            and not bump_both_arms):
                        events.append({
                            'type': 'label',
                            'x': bump_start_xy[0], 'y': bump_start_xy[1],
                            'len': bump_len, 'step': step,
                        })
                    # Coil noise tracking: count recent bump ends
                    recent_bump_ends.append(step)
                    recent_bump_ends = [s for s in recent_bump_ends
                                        if step - s <= COIL_BUMP_WINDOW]
                    if len(recent_bump_ends) >= COIL_BUMP_COUNT:
                        coil_suppress_until = step + COIL_SUPPRESS_STEPS

                    # Blade eligibility: bump with no arms, not inside a coil zone
                    if (bump_len >= BLADE_BUMP_MIN
                            and not bump_any_arm
                            and step > coil_suppress_until):
                        drift_watch = True
                        drift_start_step = step
                        drift_start_center = dark_center if dark_center is not None else ix
                    in_bump = False

        # Slope nudge
        if (fwd >= 0.4 and left_arm == 0 and right_arm == 0
                and not in_dot and not committed and not in_bump):
            clean_steps += 1
            if clean_steps % 50 == 0 and dark_center is not None:
                if orient == 'V':
                    drift = float(dark_center) - x
                    slope += drift * 0.002
                    x += drift * 0.1
                else:
                    drift = float(dark_center) - y
                    slope += drift * 0.002
                    y += drift * 0.1
        else:
            clean_steps = 0

        # Peak-arm tracking — only for opt-in short_arm traces (CTs).
        # Standard traces keep their old behavior (arms tracked only
        # when committed) to avoid regressions on blade/T_terminate
        # detection that rely on committed-window arm accumulation.
        if short_arm:
            if clean_steps >= 25:
                max_left = 0.0
                max_right = 0.0
                max_left_pos = None
                max_right_pos = None
            else:
                if left_arm > max_left:
                    max_left = left_arm
                    max_left_pos = (ix, iy)
                if right_arm > max_right:
                    max_right = right_arm
                    max_right_pos = (ix, iy)

        # === DOT JUNCTION ===
        # Two paths to firing the handler:
        #   solid dot:        dot_val >= 0.97 (existing strict gate)
        #   hollow ring:      is_hollow_ring multi-scale detector —
        #                     >= 80% annulus fill AND >= 7/8 perimeter
        #                     samples at any of HOLLOW_RING_RADII.
        # Both paths share the is_real_dot quadrant check, which
        # rejects line crossings (empty corner quadrants).  The hollow
        # path catches screw-terminal and connector symbols at varying
        # sizes (terminal hinges ~20 px, larger 30-px dots below MSP33).
        if (not muted
                and ch.is_real_dot(binary, ix, iy)
                and (dot_val >= DOT_FILL_THRESHOLD
                     or is_hollow_ring(binary, ix, iy))):
            if not in_dot:
                in_dot = True
                dot_arms_seen = set()
                # dot_arms_real tracks ONLY branches that passed the
                # 100-px stub/dashed probe.  dot_arms_seen by itself
                # includes discarded stubs (added before the probe),
                # so the single_branch_hollow_dot check below must use
                # dot_arms_real to avoid cornering onto a stub.  Sheet
                # 101 XREF traces near the CB ON/OFF and REMOTE
                # TRIP/CLOSE BREAKER terminals were the regression:
                # a 98-px stub right of a hollow ring counted as
                # "single branch" and the trace cornered onto the
                # dashed busbar.
                dot_arms_real = set()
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
                        if allow_dashed:
                            is_real, probe_dist = True, 0
                        else:
                            is_real, probe_dist = probe_path(
                                binary, bx, by, arm_dir, max_dist=100)
                        if not is_real:
                            events.append({
                                'type': 'branch_discarded',
                                'dir': arm_dir,
                                'reason': f'stub/dashed {probe_dist}px',
                                'step': step,
                            })
                            continue
                        bcx, bcy = find_center(binary, bx, by, ORIENT[arm_dir])
                        branches.append({
                            'x': bcx, 'y': bcy, 'dir': arm_dir,
                            'label': f'{label}->{arm_dir}',
                        })
                        events.append({'type': 'branch', 'dir': arm_dir, 'step': step})
                        dot_arms_real.add(arm_dir)
            # T-junction terminus check: AT a confirmed dot, if both
            # perpendicular sides have shown sustained connected busbar
            # signal AND the forward sensor is dead (no wire continues
            # past the dot), the wire ends here.  is_real_dot already
            # gated this block, so labels and crossings can't reach it.
            # The streak (incremented at the top of every step) ensures
            # the busbar crossing was real, not a single-pixel noise spike.
            if both_arm_streak >= T_STREAK_MIN and fwd < 0.4:
                events.append({
                    'type': 'T_terminate', 'x': ix, 'y': iy, 'step': step,
                    'reason': 'dot_with_sustained_arms_no_fwd',
                    'streak': both_arm_streak,
                })
                break
            # Single-branch corner at hollow ring dot: when exactly one
            # perpendicular branch has been recorded AND the forward
            # direction has no wire continuation past the ring, the wire
            # CORNERS here.  Without this check the trace plows forward
            # into whatever follows the ring (often a fuse-body whose
            # outline matches fuse_enter), then dies at fuse_giveup.
            # Sheet 14 CB31 L1_bot/L2_bot were the trigger case: the
            # bridge dropped the trace onto the ring, then the trace
            # walked into the fuse below and gave up.
            # PE traces (allow_dashed=True) are excluded because their
            # arm branches are accepted without the 100-px stub probe,
            # so a dashed boundary line crossing the trace can register
            # as a "single branch" and corner the trace onto an
            # unrelated dashed feature.  Sheet 101 PE__2_down was the
            # regression: it cornered at (1276,1504) and (3080,1505)
            # walking the dashed perimeter of the Grounding Pad area
            # instead of dead-ending at its true wire end.
            if (len(dot_arms_real) == 1
                    and is_hollow_ring(binary, ix, iy)
                    and fwd < 0.4
                    and both_arm_streak < T_STREAK_MIN
                    and not allow_dashed):
                fwd_check_x = ix + dx_s * (DOT_RADIUS + 4)
                fwd_check_y = iy + dy_s * (DOT_RADIUS + 4)
                fwd_real = False
                if 0 <= fwd_check_x < W and 0 <= fwd_check_y < H:
                    fwd_real, _ = probe_path(
                        binary, fwd_check_x, fwd_check_y,
                        direction, max_dist=20)
                if not fwd_real:
                    turn = next(iter(dot_arms_real))
                    tdx, tdy = DIR_DX[turn], DIR_DY[turn]
                    new_orient = ORIENT[turn]
                    found_turn = False
                    for d in range(DOT_RADIUS + 2, 40):
                        sx2 = ix + tdx * d
                        sy2 = iy + tdy * d
                        if not (0 <= sx2 < W and 0 <= sy2 < H):
                            continue
                        loc2 = locked_scan(binary, sx2, sy2, new_orient,
                                           wire_radius=15)
                        if loc2['dark_center'] is None:
                            continue
                        if loc2['width'] < 4 or loc2['width'] > 10:
                            continue
                        if new_orient == 'V':
                            nx2 = loc2['dark_center']; ny2 = sy2
                        else:
                            nx2 = sx2; ny2 = loc2['dark_center']
                        verify = locked_scan(binary, nx2, ny2,
                                             new_orient, wire_radius=7)
                        if verify['on_wire'] and 4 <= verify['width'] <= 8:
                            events.append({
                                'type': 'corner',
                                'x': ix, 'y': iy, 'turn': turn, 'step': step,
                                'reason': 'single_branch_hollow_dot',
                            })
                            x, y = float(nx2), float(ny2)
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
                            in_dot = False
                            dot_arms_seen = set()
                            dot_arms_real = set()
                            all_paths.append([(int(x), int(y))])
                            found_turn = True
                            break
                    if found_turn:
                        continue
            x += slope; x += dx_s; y += dy_s
            continue
        else:
            in_dot = False

        # Forward commit — but NOT while we're inside a bump or drift watch.
        # A blade looks like: bump (forward dies) → drift. If we commit
        # mid-bump, the bump never ends and the blade is missed.
        #
        # In allow_dashed mode, peek further ahead before counting this as
        # a dead step. If a dash exists within DASHED_FWD_LOOKAHEAD, we're
        # just inside a dash-gap — keep walking without committing.
        if fwd < 0.4 and not in_bump and not drift_watch:
            dead_step = True
            if allow_dashed and forward_dash_exists(
                    binary, ix, iy, direction):
                dead_step = False
            if dead_step:
                fwd_dead_count += 1
                if fwd_dead_count >= FWD_COMMIT_STEPS and not committed:
                    committed = True
                    drift_positions = [(ix, iy)]
                    max_left = max_right = 0.0
            else:
                if not committed:
                    fwd_dead_count = 0
        else:
            if not committed:
                fwd_dead_count = 0

        if committed:
            if not short_arm:
                # Legacy behavior: track arm peaks only while committed.
                # Positions update alongside values so non-short_arm traces
                # still have peak_pos available when a corner fires.
                if left_arm > max_left:
                    max_left = left_arm
                    max_left_pos = (ix, iy)
                if right_arm > max_right:
                    max_right = right_arm
                    max_right_pos = (ix, iy)
            drift_positions.append((ix, iy))
            if circle < 0.05 or not on_wire:
                dx_drift = (abs(drift_positions[-1][0] - drift_positions[0][0])
                            if len(drift_positions) >= 5 else 0)
                hl = max_left >= 0.4
                hr = max_right >= 0.4
                if hl and hr:
                    # Kink-junction dot: when a VERTICAL trace
                    # T_terminates against a HORIZONTAL busbar that
                    # extends substantially in both directions, the
                    # wire-bus joint is a 3-way junction.  Emit a
                    # 'dot' event with reason='kink_junction' at the
                    # bus body row so pass-2 has a seed point from
                    # which to fire perpendicular candidates and
                    # walk the bus to the next kink.  Trace flow is
                    # unchanged — T_terminate still fires immediately
                    # after.  Short perpendicular stubs (< 100 px on
                    # either side) fail the extent check and DON'T
                    # produce a kink dot — those are real wire ends.
                    # Calibrated on sheet 15 24V DC bus (CB32-35),
                    # where the cv2.threshold(140) binary places the
                    # bus body 1-3 rows away from where the trace
                    # halts at the antialiased edge.
                    bus_info = find_kink_bus_row(binary, ix, iy, orient)
                    if bus_info is not None:
                        bus_iy, l_ext, r_ext = bus_info
                        if (l_ext >= KINK_BUS_MIN_EXT
                                and r_ext >= KINK_BUS_MIN_EXT):
                            events.append({
                                'type': 'dot',
                                'x': ix, 'y': bus_iy, 'step': step,
                                'reason': 'kink_junction',
                            })
                    events.append({'type': 'T_terminate', 'x': ix, 'y': iy, 'step': step})
                    break
                if muted and orient == 'V':
                    # Vertical trace inside a dense-label zone: ignore
                    # arm fires (letter strokes, not wire corners).
                    # Reset accumulators and plow forward on locked
                    # slope.  Horizontal traces do not get this pass
                    # because inside a dense vertical-label zone the
                    # "darkness" to the side is those vertical wires,
                    # not a wire the trace is following — they should
                    # dead_end, not plow across every column.
                    max_left = max_right = 0.0
                    max_left_pos = max_right_pos = None
                    drift_positions = []
                    fwd_dead_count = 0
                    x += slope; x += dx_s; y += dy_s
                    continue
                if hl or hr:
                    # Hollow-ring lookahead suppression: when the trace
                    # is about to corner because of a perpendicular arm
                    # peak, check if a hollow ring center exists ahead
                    # in the trace direction.  Hollow rings have curved
                    # outlines that fire perpendicular arms (the curve
                    # away from the wire) — without this check, the
                    # trace mistakes the ring's outline for a real
                    # corner.  When a hollow ring is detected within
                    # 25 px ahead with small lateral tolerance, bridge
                    # to the ring center and continue forward instead
                    # of cornering.
                    ring_ahead = None
                    for d_ in range(5, 26):
                        for lat in (0, -3, 3, -6, 6):
                            fx = ix + dx_s * d_ + (lat if orient == 'V' else 0)
                            fy = iy + dy_s * d_ + (lat if orient == 'H' else 0)
                            if not (0 <= fx < W and 0 <= fy < H):
                                continue
                            if (ch.is_real_dot(binary, fx, fy)
                                    and is_hollow_ring(binary, fx, fy)):
                                ring_ahead = (fx, fy)
                                break
                        if ring_ahead is not None:
                            break
                    if ring_ahead is not None:
                        bfx, bfy = ring_ahead
                        events.append({
                            'type': 'dot',
                            'x': bfx, 'y': bfy, 'step': step,
                            'reason': 'hollow_ring_pre_corner_bridge',
                        })
                        for d_ in range(1, abs((bfx - ix) + (bfy - iy)) + 1):
                            px = ix + dx_s * d_
                            py = iy + dy_s * d_
                            all_paths[-1].append((px, py))
                            if (px, py) == ring_ahead:
                                break
                        x = float(bfx)
                        y = float(bfy)
                        committed = False
                        fwd_dead_count = 0
                        max_left = max_right = 0.0
                        in_dot = True
                        dot_arms_seen = set()
                        dot_arms_real = set()
                        in_bump = False
                        drift_watch = False
                        continue
                    turn = p1 if max_left >= max_right else p2
                    # Pivot re-seed from where the arm ACTUALLY fired
                    # (often a few steps back), not from current pos
                    # which may have walked past the corner.
                    peak_pos = max_left_pos if max_left >= max_right else max_right_pos
                    if peak_pos is not None:
                        pix, piy = peak_pos
                    else:
                        pix, piy = ix, iy
                    tdx, tdy = DIR_DX[turn], DIR_DY[turn]
                    px0 = pix + tdx * (CIRCLE_RADIUS + 1)
                    py0 = piy + tdy * (CIRCLE_RADIUS + 1)
                    # Skip the 100px stub/dashed-line check when the seed
                    # is allowed to follow dashed wires — otherwise PE's
                    # corners would always be rejected as "stubs".
                    if allow_dashed:
                        is_real = True
                    else:
                        is_real, _ = probe_path(binary, px0, py0, turn, max_dist=100)
                    if not is_real:
                        events.append({'type': 'stub_end', 'x': pix, 'y': piy, 'step': step})
                        break
                    events.append({'type': 'corner', 'x': pix, 'y': piy, 'turn': turn, 'step': step})
                    # Re-seed using locked_scan in new orientation.
                    # Walk forward from the arm-peak position (where the
                    # corner actually was), not from the current position
                    # which may be several steps past the turn.
                    new_orient = ORIENT[turn]
                    found = False
                    for d in range(1, 40):
                        sx2 = pix + tdx * d
                        sy2 = piy + tdy * d
                        if not (0 <= sx2 < W and 0 <= sy2 < H):
                            continue
                        loc2 = locked_scan(binary, sx2, sy2, new_orient, wire_radius=15)
                        if loc2['dark_center'] is None:
                            continue
                        # Require a thin wire (4-8 px) — not the merged old wire
                        if loc2['width'] < 4 or loc2['width'] > 10:
                            continue
                        if new_orient == 'V':
                            nx2 = loc2['dark_center']
                            ny2 = sy2
                        else:
                            nx2 = sx2
                            ny2 = loc2['dark_center']
                        # Verify at the snapped position
                        verify = locked_scan(binary, nx2, ny2, new_orient, wire_radius=7)
                        if verify['on_wire'] and 4 <= verify['width'] <= 8:
                            x, y = float(nx2), float(ny2)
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
                        diag_pts, diag_end = follow_diagonal(
                            binary, ix, iy, direction)
                        if diag_pts:
                            all_paths.append(diag_pts)
                            events.append({
                                'type': 'diagonal_follow',
                                'x': ix, 'y': iy,
                                'end': diag_end, 'step': step,
                                'length': len(diag_pts),
                            })
                            if diag_end == 'T_terminate':
                                events.append({
                                    'type': 'T_terminate',
                                    'x': diag_pts[-1][0],
                                    'y': diag_pts[-1][1],
                                    'step': step,
                                })
                            elif diag_end == 'dead_end':
                                events.append({
                                    'type': 'dead_end',
                                    'x': diag_pts[-1][0],
                                    'y': diag_pts[-1][1],
                                    'step': step,
                                })
                        else:
                            events.append({'type': 'dead_end', 'x': ix, 'y': iy, 'step': step})
                        break
                    x += slope; x += dx_s; y += dy_s
                    continue
                elif dx_drift >= 3:
                    # Hollow-ring drift rescue: a horizontal trace
                    # walking a busbar with terminal rings on it (e.g.
                    # sheet 14 X11 strip) loses the wire ~9 px BEFORE
                    # each ring center because the ring's ~20-px hollow
                    # interior is light.  Locked-scan reports no wire,
                    # drift accumulates, and the trace exits here as
                    # `diagonal` — never reaching the ring.  Same 25-px
                    # ring-ahead lookahead the dead_end branch already
                    # uses; if a ring is just ahead in the trace
                    # direction, bridge to its center.  The dot handler
                    # at the ring then fires perpendicular arms (the
                    # terminal stem) and the trace continues forward
                    # if the busbar keeps going.
                    bridged_to = None
                    for d_ in range(1, 26):
                        fx = ix + dx_s * d_
                        fy = iy + dy_s * d_
                        if not (0 <= fx < W and 0 <= fy < H):
                            break
                        if (ch.is_real_dot(binary, fx, fy)
                                and is_hollow_ring(binary, fx, fy)):
                            bridged_to = (fx, fy)
                            break
                    if bridged_to is not None:
                        bfx, bfy = bridged_to
                        events.append({
                            'type': 'dot',
                            'x': bfx, 'y': bfy, 'step': step,
                            'reason': 'hollow_ring_drift_bridge',
                        })
                        for d_ in range(1, abs((bfx - ix) + (bfy - iy)) + 1):
                            px = ix + dx_s * d_
                            py = iy + dy_s * d_
                            all_paths[-1].append((px, py))
                            if (px, py) == bridged_to:
                                break
                        x = float(bfx)
                        y = float(bfy)
                        committed = False
                        fwd_dead_count = 0
                        max_left = max_right = 0.0
                        in_dot = True
                        dot_arms_seen = set()
                        dot_arms_real = set()
                        in_bump = False
                        drift_watch = False
                        continue
                    events.append({'type': 'diagonal', 'x': ix, 'y': iy, 'step': step})
                    break
                else:
                    diag_pts, diag_end = follow_diagonal(
                        binary, ix, iy, direction)
                    if diag_pts:
                        all_paths.append(diag_pts)
                        events.append({
                            'type': 'diagonal_follow',
                            'x': ix, 'y': iy,
                            'end': diag_end, 'step': step,
                            'length': len(diag_pts),
                        })
                        if diag_end == 'T_terminate':
                            events.append({
                                'type': 'T_terminate',
                                'x': diag_pts[-1][0],
                                'y': diag_pts[-1][1],
                                'step': step,
                            })
                        elif diag_end == 'dead_end':
                            events.append({
                                'type': 'dead_end',
                                'x': diag_pts[-1][0],
                                'y': diag_pts[-1][1],
                                'step': step,
                            })
                        break
                    # Hollow-ring bridge: when the trace would dead_end
                    # in the hollow interior of a ring terminal (a
                    # common pattern below MSP devices on 11/13), the
                    # ring's outer perimeter is dark but the trace
                    # column passes through ~5-7 px of white interior
                    # before the dot center is reached.  Look ahead up
                    # to 25 px in the trace direction for a confirmed
                    # is_real_dot + is_hollow_ring position.  If found,
                    # jump there, record the dot event, and continue
                    # tracing past the ring.
                    bridged_to = None
                    for d_ in range(1, 26):
                        fx = ix + dx_s * d_
                        fy = iy + dy_s * d_
                        if not (0 <= fx < W and 0 <= fy < H):
                            break
                        if (ch.is_real_dot(binary, fx, fy)
                                and is_hollow_ring(binary, fx, fy)):
                            bridged_to = (fx, fy)
                            break
                    if bridged_to is not None:
                        bfx, bfy = bridged_to
                        # Record the dot at the bridge target so the
                        # mapper sees the junction.
                        events.append({
                            'type': 'dot',
                            'x': bfx, 'y': bfy, 'step': step,
                            'reason': 'hollow_ring_bridge',
                        })
                        # Append intermediate path points so the
                        # visualization shows the bridge.
                        for d_ in range(1, abs((bfx - ix) + (bfy - iy)) + 1):
                            px = ix + dx_s * d_
                            py = iy + dy_s * d_
                            all_paths[-1].append((px, py))
                            if (px, py) == bridged_to:
                                break
                        x = float(bfx)
                        y = float(bfy)
                        committed = False
                        fwd_dead_count = 0
                        max_left = max_right = 0.0
                        in_dot = True
                        dot_arms_seen = set()
                        dot_arms_real = set()
                        in_bump = False
                        drift_watch = False
                        continue
                    events.append({'type': 'dead_end', 'x': ix, 'y': iy, 'step': step})
                    break

        x += slope
        x += dx_s
        y += dy_s

    return all_paths, events, branches


# =============================================================================
# Seed templates — anchored on OCR text positions, defined in templates.py
# =============================================================================

from templates import load_text_anchors, get_all_seeds


def resolve_seeds_for_image(image_path):
    """Look up the OCR CSV next to the image and return all template seeds.

    Tries a few conventions in order:
      1. `<image_stem>_paragraphs.csv` next to the image (new pipeline)
      2. `<image_stem>_text_500dpi.csv` next to the image (legacy pipeline)
      3. Standard sheet-101 CSV in pipeline_500dpi/ (new)
      4. Standard sheet-101 CSV in extraction_results/ (legacy)
    """
    from pathlib import Path
    img_path = Path(image_path)
    candidates = [
        img_path.with_name(img_path.stem + '_paragraphs.csv'),
        img_path.with_name(img_path.stem + '_text_500dpi.csv'),
        Path('pipeline_500dpi/10_sheet_101_paragraphs.csv'),
        Path('extraction_results/10_sheet_101_text_500dpi.csv'),
    ]
    for c in candidates:
        if c.exists():
            return get_all_seeds(load_text_anchors(str(c)))
    raise FileNotFoundError(
        f'No OCR CSV found for image {image_path}. '
        f'Tried: {[str(c) for c in candidates]}')


def draw_trace(img, paths, events, branches=None, color=(255, 100, 0)):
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
    ap.add_argument('--image', default='pipeline_500dpi/10_sheet_101.png')
    ap.add_argument('--seed', help='CB seed name')
    ap.add_argument('--x', type=int)
    ap.add_argument('--y', type=int)
    ap.add_argument('--dir', help='up/down/left/right')
    ap.add_argument('--label', default='trace')
    ap.add_argument('--output', default='pipeline_500dpi/{label}_trace.png')
    args = ap.parse_args()

    if args.seed:
        all_seeds = resolve_seeds_for_image(args.image)
        if args.seed not in all_seeds:
            print(f'Unknown seed {args.seed}. Options: {sorted(all_seeds.keys())}')
            return
        sx, sy, sdir = all_seeds[args.seed]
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

    print(f'\nSaved: {out_path}')


if __name__ == '__main__':
    main()
