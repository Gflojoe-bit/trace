#!/usr/bin/env python3
"""
Run every seed from every template (CB + PB) and draw them all on one image.

Used to see how the tracer behaves on a full sheet before we add support
for dashed-line traces. PB seeds will currently dead-end at the dashed
ground wire — that's expected and what we want to see.
"""
import cv2
import numpy as np
import argparse
import json
import re
from pathlib import Path

from crosshair_tracer import Crosshair, find_center, ORIENT, DOT_RADIUS
from trace_from_seed import trace_slope
from templates import (
    load_text_anchors, find_anchors, find_anchors_by_prefix,
    find_anchors_by_regex, find_anchors_by_any_regex,
    resolve_template, resolve_xref_template, resolve_terminal_template,
    resolve_family_template,
    resolve_pe_busbar_template, resolve_ct_template,
    resolve_pe_wire_label_template,
    find_shared_row_ys, _collect_terminal_like_anchors,
    find_dense_label_zones,
    CB_TEMPLATE, CB_FAMILY, MSP_FAMILY, DBK_FAMILY, MOV_FAMILY, CONT_FAMILY,
    CR_FAMILY, ESR_FAMILY,
    PB_TEMPLATE, XREF_TEMPLATE, TERMINAL_TEMPLATE,
    PE_TEMPLATE, PE_BUSBAR_TEMPLATE, CT_TEMPLATE, PE_WIRE_LABEL_TEMPLATE,
    _xref_seed_id, _terminal_seed_id, _pe_seed_id, _ct_seed_id,
    _pe_wire_seed_id,
)


# Distinct colors per seed group
CB_COLORS = {
    'L1': (255, 100,   0),  # blue
    'L2': (  0, 255,   0),  # green
    'L3': (  0,   0, 255),  # red
}
PB_COLORS = {
    'top':    (255,   0, 255),  # magenta
    'right':  (255, 200,   0),  # orange-cyan
    'bottom': (  0, 200, 255),  # yellow
}
XREF_COLORS = {
    'left':   (255, 255, 100),  # cyan
    'right':  (255, 255, 100),
    'top':    (255,   0, 255),  # magenta — distinct from the yellow schematic wires
    'bottom': (255,   0, 255),
}
TERM_COLORS = {
    'up':    (150, 255, 150),
    'down':  (150, 255, 150),
    'left':  (255, 150, 255),
    'right': (255, 150, 255),
}
PE_COLORS = {
    'up':    (0, 150, 255),    # orange
    'down':  (0, 150, 255),
    'left':  (0, 150, 255),
    'right': (0, 150, 255),
}
CT_COLORS = {
    'up':    (200, 100, 255),   # pink/violet
    'down':  (200, 100, 255),
}
BRANCH_COLOR = (0, 255, 255)


def _trace_untraced_branches(primary_results, binary, ch, mute_zones,
                             perp_tol=6, min_follow=30, min_wire_len=30,
                             row_col_tol=8, row_col_min_neighbors=2):
    """Pass-2 tracer: treat each detected dot as a candidate seed (like
    a terminal template), generate 4-direction candidates, apply the
    same terminal/xref rules:
      - Shared-row suppression: dot in a row of dots → no left/right
      - Shared-column suppression: dot in a column of dots → no up/down
      - Snap-seed-to-wire: place each candidate on a real narrow wire
      - Coverage check: drop candidates already covered by primary path
      - Lasso safety net: drop traces with > 5 corners

    Catches busbar branches off isolated dots that no primary seed
    ever followed.
    """
    from templates import snap_seed_to_wire
    H, W = binary.shape

    # Index all primary path points (cell-binned for fast proximity check)
    all_points = [(p[0], p[1])
                  for r in primary_results
                  for sp in r['paths']
                  for p in sp]

    # Collect ALL unique dot positions across primary traces, AND
    # track each dot's reason (when present).  'kink_junction' dots
    # mark vertical-wire-to-busbar joints (sheet 15 CB32-35 at the
    # 24V DC bus) where the shared-row suppression should NOT apply
    # — the busbar segments between adjacent kinks are exactly the
    # wires pass-2 needs to discover.
    dot_reason = {}
    for r in primary_results:
        for ev in r['events']:
            if ev.get('type') != 'dot':
                continue
            key = (ev['x'], ev['y'])
            rsn = ev.get('reason', '')
            # Prefer 'kink_junction' if any trace reports it here.
            if dot_reason.get(key) == 'kink_junction':
                continue
            dot_reason[key] = rsn
    dots_list = sorted(dot_reason.keys())

    DDX = {'up': 0, 'down': 0, 'left': -1, 'right': 1}
    DDY = {'up': -1, 'down': 1, 'left': 0, 'right': 0}

    def _shared_row(dx, dy):
        """At least row_col_min_neighbors other dots within row_col_tol of y=dy."""
        return sum(1 for px, py in dots_list
                   if abs(py - dy) <= row_col_tol
                   and abs(px - dx) > row_col_tol) >= row_col_min_neighbors

    def _shared_col(dx, dy):
        """At least row_col_min_neighbors other dots within row_col_tol of x=dx."""
        return sum(1 for px, py in dots_list
                   if abs(px - dx) <= row_col_tol
                   and abs(py - dy) > row_col_tol) >= row_col_min_neighbors

    def _covered(bx, by, bdir):
        """Branch direction is COVERED if some primary path actually
        WALKED in that direction across the band — not just crossed
        through it at a single point.

        Earlier version checked any point within perp_tol AND beyond
        min_follow.  That false-fired on perpendicular traces that
        happen to have one path point in the band (e.g. a vertical
        trace passing through y=2133 at x=981 made horizontal cross-
        links from (914, 2133) appear "covered").

        Corrected: require the path to have band points starting near
        the seed (within ±5 px) AND extending by min_follow in the
        target direction.  That is the signature of a path that
        actually followed the wire in the seed's direction.
        """
        dx, dy = DDX[bdir], DDY[bdir]
        START_TOL = 5
        for r in primary_results:
            for sp in r['paths']:
                if dx != 0:  # horizontal
                    band_xs = [p[0] for p in sp if abs(p[1] - by) <= perp_tol]
                    if len(band_xs) < 2: continue
                    if dx > 0:
                        if max(band_xs) - bx >= min_follow and min(band_xs) <= bx + START_TOL:
                            return True
                    else:
                        if bx - min(band_xs) >= min_follow and max(band_xs) >= bx - START_TOL:
                            return True
                else:  # vertical
                    band_ys = [p[1] for p in sp if abs(p[0] - bx) <= perp_tol]
                    if len(band_ys) < 2: continue
                    if dy > 0:
                        if max(band_ys) - by >= min_follow and min(band_ys) <= by + START_TOL:
                            return True
                    else:
                        if by - min(band_ys) >= min_follow and max(band_ys) >= by - START_TOL:
                            return True
        return False

    def _wire_extent(bx, by, bdir, max_dist=300):
        dx, dy = DDX[bdir], DDY[bdir]
        last_dark = 0
        for d_ in range(1, max_dist + 1):
            nx, ny = bx + dx * d_, by + dy * d_
            if not (0 <= nx < W and 0 <= ny < H): break
            if dy != 0:
                lo, hi = max(0, nx - 3), min(W, nx + 4)
                dark = bool(np.any(binary[ny, lo:hi] > 0))
            else:
                lo, hi = max(0, ny - 3), min(H, ny + 4)
                dark = bool(np.any(binary[lo:hi, nx] > 0))
            if dark: last_dark = d_
            elif d_ - last_dark > 8: break
        return last_dark

    # For each dot, generate 4-direction candidates with terminal rules
    DOT_EDGE_PX = 12  # offset from dot center where seed sits
    candidates = []
    skipped_shared = 0
    skipped_covered = 0
    skipped_short = 0

    for dx, dy in dots_list:
        is_kink = dot_reason.get((dx, dy)) == 'kink_junction'
        in_row = _shared_row(dx, dy)
        in_col = _shared_col(dx, dy)
        for sdir in ('up', 'down', 'left', 'right'):
            # Apply shared-row/col suppression (mirrors TERMINAL template)
            # — but BYPASS for kink_junction dots, whose entire purpose
            # is to seed perpendicular-along-the-bus traces.  Lasso
            # safety (>5 corners) and coverage check still apply.
            if sdir in ('left', 'right') and in_row and not is_kink:
                skipped_shared += 1
                continue  # walking along the row would lasso/duplicate
            if sdir in ('up', 'down') and in_col and not is_kink:
                skipped_shared += 1
                continue
            # Seed position: just outside dot edge in this direction
            sx = dx + DDX[sdir] * DOT_EDGE_PX
            sy = dy + DDY[sdir] * DOT_EDGE_PX
            # Snap to actual wire (terminal-style)
            snapped = snap_seed_to_wire(binary, sx, sy, sdir)
            sx2, sy2 = snapped[0], snapped[1]
            # Drop if no wire of meaningful length in this direction.
            # Kink dots BYPASS this check — the bus has a ~25-px gap
            # at the wire-column kink that _wire_extent's 8-px gap
            # tolerance can't cross.  We already confirmed the bus
            # extends ≥ 100 px on each side during the kink detection
            # in the tracer, so the wire is there.
            ext = _wire_extent(sx2, sy2, sdir)
            if ext < min_wire_len and not is_kink:
                skipped_short += 1
                continue
            # Drop if a primary trace already covers this direction
            if _covered(sx2, sy2, sdir):
                skipped_covered += 1
                continue
            candidates.append((sx2, sy2, sdir,
                               f"P2_dot_{dx}_{dy}_{sdir}"))

    # Dedupe by (binned position, dir)
    seen = set(); new_seeds = []
    for sx, sy, sdir, lbl in candidates:
        key = (sx // 8, sy // 8, sdir)
        if key in seen: continue
        seen.add(key)
        new_seeds.append((sx, sy, sdir, lbl))

    print(f'\n[Pass 2] dots={len(dots_list)} '
          f'skipped(shared/cov/short)={skipped_shared}/{skipped_covered}/{skipped_short} '
          f'candidates={len(new_seeds)}')

    pass2_results = []
    LASSO_CORNER_LIMIT = 5
    for sx, sy, sdir, lbl in new_seeds:
        r = trace_one(
            binary, ch, sx, sy, sdir, lbl, mute_zones=mute_zones)
        n_corners = sum(1 for e in r['events'] if e.get('type') == 'corner')
        if n_corners > LASSO_CORNER_LIMIT:
            print(f'  [Pass 2] discarded {lbl} ({n_corners} corners — lassoed)')
            continue
        pass2_results.append(r)
    return pass2_results


def trace_one(binary, ch, sx, sy, sdir, label,
              allow_dashed=False, short_arm=False, mute_zones=None,
              max_steps=50000):
    H, W = binary.shape
    if not (0 <= sx < W and 0 <= sy < H):
        # Seed landed outside the image — likely a label near a crop edge.
        return {
            'label':  label,
            'seed':   (sx, sy),
            'dir':    sdir,
            'paths':  [],
            'events': [{'type': 'out_of_bounds', 'x': sx, 'y': sy}],
            'branches': [],
        }
    cx, cy = find_center(binary, sx, sy, ORIENT[sdir])
    paths, events, branches = trace_slope(
        binary, cx, cy, sdir, ch, label,
        allow_dashed=allow_dashed, short_arm=short_arm,
        mute_zones=mute_zones, max_steps=max_steps)
    return {
        'label': label,
        'seed':  (cx, cy),
        'dir':   sdir,
        'paths': paths,
        'events': events,
        'branches': branches,
    }


def draw_result(vis, r, color, thickness):
    for seg in r['paths']:
        for j in range(len(seg) - 1):
            cv2.line(vis, seg[j], seg[j + 1], color, thickness)
    if r['paths']:
        cv2.drawMarker(vis, r['paths'][0][0], (0, 255, 255),
                       cv2.MARKER_STAR, 18, 3)
    for ev in r['events']:
        if 'x' not in ev or 'y' not in ev:
            continue
        pos = (ev['x'], ev['y'])
        t = ev['type']
        if t == 'dot':
            cv2.circle(vis, pos, DOT_RADIUS, (0, 0, 255), 2)
        elif t == 'corner':
            cv2.circle(vis, pos, 8, (0, 165, 255), -1)
        elif t == 'T_terminate':
            cv2.drawMarker(vis, pos, (0, 0, 255),
                           cv2.MARKER_DIAMOND, 20, 3)
        elif t == 'stub_end':
            cv2.drawMarker(vis, pos, (0, 0, 255),
                           cv2.MARKER_SQUARE, 20, 3)
        elif t == 'blade':
            cv2.drawMarker(vis, pos, (255, 0, 255),
                           cv2.MARKER_STAR, 30, 4)
            cv2.putText(vis, 'BLADE', (pos[0] + 18, pos[1] + 5),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 0, 255), 2)
        elif t == 'label':
            cv2.circle(vis, pos, 10, (0, 255, 255), 2)
        elif t == 'dead_end':
            cv2.drawMarker(vis, pos, (0, 0, 255),
                           cv2.MARKER_CROSS, 18, 3)
        elif t == 'fuse_enter':
            cv2.drawMarker(vis, pos, (255, 100, 255),
                           cv2.MARKER_TRIANGLE_DOWN, 14, 2)
        elif t == 'fuse_exit':
            cv2.drawMarker(vis, pos, (255, 100, 255),
                           cv2.MARKER_TRIANGLE_UP, 14, 2)
    for b in r['branches']:
        cv2.circle(vis, (b['x'], b['y']), 6, BRANCH_COLOR, -1)


def print_summary(group, results):
    print(f"\n=== {group} ===")
    fmt = (f"{'seed':>14s}  {'segs':>4s}  {'dots':>4s}  {'lbls':>4s}  "
           f"{'corn':>4s}  {'br':>3s}  {'fuse':>4s}  {'blades':>6s}  {'stop':>12s}")
    print(fmt)
    print('-' * 80)
    for r in results:
        events = r['events']
        dots = len([e for e in events if e['type'] == 'dot'])
        lbls = len([e for e in events if e['type'] == 'label'])
        corn = len([e for e in events if e['type'] == 'corner'])
        fuse = len([e for e in events if e['type'] == 'fuse_enter'])
        blades = len([e for e in events if e['type'] == 'blade'])
        br = len(r['branches'])
        stop = events[-1]['type'] if events else 'max'
        print(f"{r['label']:>14s}  {len(r['paths']):>4d}  {dots:>4d}  "
              f"{lbls:>4d}  {corn:>4d}  {br:>3d}  {fuse:>4d}  "
              f"{blades:>6d}  {stop:>12s}")


def result_to_segment(r, kind):
    """Flatten one trace result into a JSON-serializable segment record.

    The tracer returns a list of path segments (corners split the trace into
    multiple polylines); we keep each as a sub-path so the mapper can see the
    corner geometry. Events and branches travel through verbatim — any
    ints wrapped by numpy are coerced so json.dump doesn't blow up.
    """
    def _py(v):
        try:
            return v.item()
        except AttributeError:
            return v

    sub_paths = [[[int(_py(x)), int(_py(y))] for (x, y) in seg]
                 for seg in r['paths']]
    flat_events = []
    for ev in r['events']:
        flat_events.append({k: _py(v) for k, v in ev.items()})
    flat_branches = []
    for b in r['branches']:
        flat_branches.append({k: _py(v) for k, v in b.items()})
    sx, sy = r['seed']
    return {
        'kind':      kind,
        'seed_id':   r['label'],
        'seed_pos':  [int(_py(sx)), int(_py(sy))],
        'seed_dir':  r['dir'],
        'sub_paths': sub_paths,
        'events':    flat_events,
        'branches':  flat_branches,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--image', default='pipeline_500dpi/10_sheet_101.png')
    ap.add_argument('--csv',   default='pipeline_500dpi/10_sheet_101_paragraphs.csv')
    ap.add_argument('--output', default='pipeline_500dpi/all_templates_trace.png')
    ap.add_argument('--segments-json',
                    help='If set, write per-seed segment records here as JSON')
    args = ap.parse_args()

    img = cv2.imread(args.image)
    if img is None:
        print(f'cannot load {args.image}')
        return
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    _, binary = cv2.threshold(gray, 140, 255, cv2.THRESH_BINARY_INV)
    ch = Crosshair()

    anchors = load_text_anchors(args.csv)
    shared_rows = find_shared_row_ys(_collect_terminal_like_anchors(anchors))
    mute_zones = find_dense_label_zones(anchors)
    print(f'Image: {img.shape[1]}x{img.shape[0]}')
    if shared_rows:
        print(f'Shared rows (boundary/bus): {sorted(shared_rows)}')
    if mute_zones:
        print(f'Dense-label mute zones ({len(mute_zones)}):')
        for i, (xl, xh, yl, yh) in enumerate(mute_zones):
            print(f'  zone {i}: x={xl}-{xh}  y={yl}-{yh}')

    # === CB trace (family resolver — picks variant per instance) ===
    cb_results = []
    for cb_anchor in find_anchors_by_regex(anchors, CB_FAMILY['label_regex']):
        cb_id = cb_anchor['text'].lstrip('-')   # 'CB1', 'CB10A', etc.
        tpl = resolve_family_template(CB_FAMILY, cb_anchor, binary)
        if tpl['variant'] is None:
            print(f"  [CB] {cb_anchor['text']} @ ({cb_anchor['cx']},{cb_anchor['cy']}): "
                  f"no variant matched ({tpl['hit_count']}/{tpl['pin_count']} pins on wire) — skipping seeds")
            continue
        if len(list(find_anchors_by_regex(anchors, CB_FAMILY['label_regex']))) > 1:
            seed_prefix = f'{cb_id}_'
        else:
            seed_prefix = ''
        for name, (sx, sy, sdir) in tpl['seeds'].items():
            cb_results.append(trace_one(
                binary, ch, sx, sy, sdir, f'{seed_prefix}{name}',
                mute_zones=mute_zones))

    # === MSP trace (family resolver) ===
    msp_results = []
    for msp_anchor in find_anchors_by_regex(anchors, MSP_FAMILY['label_regex']):
        msp_id = msp_anchor['text'].lstrip('-')
        tpl = resolve_family_template(MSP_FAMILY, msp_anchor, binary)
        if tpl['variant'] is None:
            print(f"  [MSP] {msp_anchor['text']} @ ({msp_anchor['cx']},{msp_anchor['cy']}): "
                  f"no variant matched ({tpl['hit_count']}/{tpl['pin_count']} pins on wire) — skipping seeds")
            continue
        for name, (sx, sy, sdir) in tpl['seeds'].items():
            msp_results.append(trace_one(
                binary, ch, sx, sy, sdir, f'{msp_id}_{name}',
                mute_zones=mute_zones))

    # === DBK trace (family resolver) ===
    dbk_results = []
    for dbk_anchor in find_anchors_by_regex(anchors, DBK_FAMILY['label_regex']):
        dbk_id = dbk_anchor['text'].lstrip('-')
        tpl = resolve_family_template(DBK_FAMILY, dbk_anchor, binary)
        if tpl['variant'] is None:
            print(f"  [DBK] {dbk_anchor['text']} @ ({dbk_anchor['cx']},{dbk_anchor['cy']}): "
                  f"no variant matched ({tpl['hit_count']}/{tpl['pin_count']} pins on wire) — skipping seeds")
            continue
        for name, (sx, sy, sdir) in tpl['seeds'].items():
            dbk_results.append(trace_one(
                binary, ch, sx, sy, sdir, f'{dbk_id}_{name}',
                mute_zones=mute_zones))

    # === MOV trace (family resolver) ===
    mov_results = []
    for mov_anchor in find_anchors_by_regex(anchors, MOV_FAMILY['label_regex']):
        mov_id = mov_anchor['text'].lstrip('-')
        tpl = resolve_family_template(MOV_FAMILY, mov_anchor, binary)
        if tpl['variant'] is None:
            print(f"  [MOV] {mov_anchor['text']} @ ({mov_anchor['cx']},{mov_anchor['cy']}): "
                  f"no variant matched ({tpl['hit_count']}/{tpl['pin_count']} pins on wire) — skipping seeds")
            continue
        for name, (sx, sy, sdir) in tpl['seeds'].items():
            mov_results.append(trace_one(
                binary, ch, sx, sy, sdir, f'{mov_id}_{name}',
                mute_zones=mute_zones))

    # === CONT trace (family resolver) ===
    cont_results = []
    for cont_anchor in find_anchors_by_regex(anchors, CONT_FAMILY['label_regex']):
        # OCR sometimes glues the +E13 modifier into the device label.
        # Sanitize for the seed-id prefix: strip leading '-' and any
        # trailing '+E<digits>' so 'CONT10+E13' becomes 'CONT10'.
        cont_id = re.sub(r'\+E[0-9]+$', '', cont_anchor['text'].lstrip('-'))
        tpl = resolve_family_template(CONT_FAMILY, cont_anchor, binary)
        if tpl['variant'] is None:
            print(f"  [CONT] {cont_anchor['text']} @ ({cont_anchor['cx']},{cont_anchor['cy']}): "
                  f"no variant matched ({tpl['hit_count']}/{tpl['pin_count']} pins on wire) — skipping seeds")
            continue
        for name, (sx, sy, sdir) in tpl['seeds'].items():
            cont_results.append(trace_one(
                binary, ch, sx, sy, sdir, f'{cont_id}_{name}',
                mute_zones=mute_zones))

    # === CR trace (family resolver) ===
    cr_results = []
    for cr_anchor in find_anchors_by_regex(anchors, CR_FAMILY['label_regex']):
        cr_id = cr_anchor['text'].lstrip('-')
        tpl = resolve_family_template(CR_FAMILY, cr_anchor, binary)
        if tpl['variant'] is None:
            print(f"  [CR] {cr_anchor['text']} @ ({cr_anchor['cx']},{cr_anchor['cy']}): "
                  f"no variant matched ({tpl['hit_count']}/{tpl['pin_count']} pins on wire) — skipping seeds")
            continue
        for name, (sx, sy, sdir) in tpl['seeds'].items():
            cr_results.append(trace_one(
                binary, ch, sx, sy, sdir, f'{cr_id}_{name}',
                mute_zones=mute_zones))

    # === ESR trace (family resolver) ===
    # Only aux-contact ESR labels (clean "-ESRn") match the regex —
    # housing labels with OCR-glued model numbers ("-ESR23TK2923")
    # don't.  For clean-labelled housings, the family resolver's
    # narrow-vertical-wire check rejects the variant (housing seeds
    # don't land on narrow wires) so no spurious seeds emit.
    esr_results = []
    for esr_anchor in find_anchors_by_regex(anchors, ESR_FAMILY['label_regex']):
        esr_id = esr_anchor['text'].lstrip('-')
        tpl = resolve_family_template(ESR_FAMILY, esr_anchor, binary)
        if tpl['variant'] is None:
            print(f"  [ESR] {esr_anchor['text']} @ ({esr_anchor['cx']},{esr_anchor['cy']}): "
                  f"no variant matched ({tpl['hit_count']}/{tpl['pin_count']} pins on wire) — skipping seeds (likely housing)")
            continue
        for name, (sx, sy, sdir) in tpl['seeds'].items():
            esr_results.append(trace_one(
                binary, ch, sx, sy, sdir, f'{esr_id}_{name}',
                mute_zones=mute_zones))

    # === PB trace ===
    pb_results = []
    for pb_anchor in find_anchors_by_prefix(anchors, PB_TEMPLATE['label_prefix']):
        pb_id = pb_anchor['text'].lstrip('-')
        tpl = resolve_template(PB_TEMPLATE, pb_anchor)
        for name, (sx, sy, sdir) in tpl['seeds'].items():
            pb_results.append(trace_one(binary, ch, sx, sy, sdir, f'{pb_id}_{name}',
                                        mute_zones=mute_zones))

    # === XREF trace ===
    xref_results = []
    xref_counts = {}
    for xr_anchor in find_anchors_by_regex(anchors, XREF_TEMPLATE['label_regex']):
        base_id = _xref_seed_id(xr_anchor['text'])
        xref_counts[base_id] = xref_counts.get(base_id, 0) + 1
        instance_id = (base_id if xref_counts[base_id] == 1
                       else f'{base_id}__{xref_counts[base_id]}')
        tpl = resolve_xref_template(XREF_TEMPLATE, xr_anchor, binary=binary)
        for name, (sx, sy, sdir) in tpl['seeds'].items():
            xref_results.append(trace_one(
                binary, ch, sx, sy, sdir, f'{instance_id}_{name}',
                mute_zones=mute_zones))

    # === TERMINAL trace ===
    term_results = []
    term_counts = {}
    # Phase-ground terminal labels (e.g. "3P", "4P") sit on dashed
    # ground wires by schematic convention.  The default terminal trace
    # would die at the first 8-px dash gap.  Detect this pattern at
    # the anchor and enable allow_dashed for those seeds only.
    import re as _re
    _phase_ground_re = _re.compile(r'^\d[Pp]$')
    for tm_anchor in find_anchors_by_any_regex(
            anchors, TERMINAL_TEMPLATE['label_regexes']):
        base_id = _terminal_seed_id(tm_anchor['text'])
        term_counts[base_id] = term_counts.get(base_id, 0) + 1
        instance_id = (base_id if term_counts[base_id] == 1
                       else f'{base_id}__{term_counts[base_id]}')
        tpl = resolve_terminal_template(TERMINAL_TEMPLATE, tm_anchor, binary=binary, ch=ch, shared_row_ys=shared_rows)
        is_phase_ground = bool(_phase_ground_re.match(tm_anchor['text']))
        for name, (sx, sy, sdir) in tpl['seeds'].items():
            term_results.append(trace_one(
                binary, ch, sx, sy, sdir, f'{instance_id}_{name}',
                allow_dashed=is_phase_ground,
                mute_zones=mute_zones))

    # === PE trace ===
    pe_results = []
    pe_counts = {}
    pe_allow_dashed = PE_TEMPLATE.get('allow_dashed', False)
    for pe_anchor in find_anchors_by_regex(anchors, PE_TEMPLATE['label_regex']):
        base_id = _pe_seed_id(pe_anchor['text'])
        pe_counts[base_id] = pe_counts.get(base_id, 0) + 1
        instance_id = (base_id if pe_counts[base_id] == 1
                       else f'{base_id}__{pe_counts[base_id]}')
        tpl = resolve_terminal_template(PE_TEMPLATE, pe_anchor, binary=binary, ch=ch, shared_row_ys=shared_rows)
        for name, (sx, sy, sdir) in tpl['seeds'].items():
            pe_results.append(trace_one(
                binary, ch, sx, sy, sdir, f'{instance_id}_{name}',
                allow_dashed=pe_allow_dashed, mute_zones=mute_zones))

    # === CT trace ===
    ct_results = []
    ct_counts = {}
    ct_allow_dashed = CT_TEMPLATE.get('allow_dashed', False)
    ct_short_arm    = CT_TEMPLATE.get('short_arm',    False)
    for ct_anchor in find_anchors_by_regex(anchors, CT_TEMPLATE['label_regex']):
        base_id = _ct_seed_id(ct_anchor['text'])
        ct_counts[base_id] = ct_counts.get(base_id, 0) + 1
        instance_id = (base_id if ct_counts[base_id] == 1
                       else f'{base_id}__{ct_counts[base_id]}')
        tpl = resolve_ct_template(CT_TEMPLATE, ct_anchor, binary)
        for name, (sx, sy, sdir) in tpl['seeds'].items():
            ct_results.append(trace_one(
                binary, ch, sx, sy, sdir, f'{instance_id}_{name}',
                allow_dashed=ct_allow_dashed,
                short_arm=ct_short_arm, mute_zones=mute_zones))

    # === PE-busbar trace ===
    busbar_results = []
    busbar_counts = {}
    busbar_allow_dashed = PE_BUSBAR_TEMPLATE.get('allow_dashed', False)
    for pb_anchor in find_anchors_by_regex(anchors, PE_BUSBAR_TEMPLATE['label_regex']):
        base_id = _pe_seed_id(pb_anchor['text'])
        busbar_counts[base_id] = busbar_counts.get(base_id, 0) + 1
        instance_id = (base_id if busbar_counts[base_id] == 1
                       else f'{base_id}__{busbar_counts[base_id]}')
        tpl = resolve_pe_busbar_template(PE_BUSBAR_TEMPLATE, pb_anchor)
        for name, (sx, sy, sdir) in tpl['seeds'].items():
            busbar_results.append(trace_one(
                binary, ch, sx, sy, sdir, f'{instance_id}_{name}',
                allow_dashed=busbar_allow_dashed, mute_zones=mute_zones))

    # === PE-wire-label trace (10HTR1PE, -Q1:PE, etc.) ===
    pew_results = []
    pew_counts = {}
    pew_allow_dashed = PE_WIRE_LABEL_TEMPLATE.get('allow_dashed', False)
    for pew_anchor in find_anchors_by_regex(
            anchors, PE_WIRE_LABEL_TEMPLATE['label_regex']):
        base_id = _pe_wire_seed_id(pew_anchor['text'])
        pew_counts[base_id] = pew_counts.get(base_id, 0) + 1
        instance_id = (base_id if pew_counts[base_id] == 1
                       else f'{base_id}__{pew_counts[base_id]}')
        tpl = resolve_pe_wire_label_template(
            PE_WIRE_LABEL_TEMPLATE, pew_anchor, binary=binary,
            shared_row_ys=shared_rows)
        for name, (sx, sy, sdir) in tpl['seeds'].items():
            pew_results.append(trace_one(
                binary, ch, sx, sy, sdir, f'{instance_id}_{name}',
                allow_dashed=pew_allow_dashed, mute_zones=mute_zones))

    print_summary('CB template', cb_results)
    print_summary('MSP template', msp_results)
    print_summary('DBK template', dbk_results)
    print_summary('MOV template', mov_results)
    print_summary('CONT template', cont_results)
    print_summary('CR template', cr_results)
    print_summary('ESR template', esr_results)
    print_summary('PB template', pb_results)
    print_summary('XREF template', xref_results)
    print_summary('TERM template', term_results)
    print_summary('PE template', pe_results)
    print_summary('PE-busbar template', busbar_results)
    print_summary('PE-wire-label template', pew_results)
    print_summary('CT template', ct_results)

    # === Pass 2: trace untraced branches ===
    # Primary seeds record `branch` events at every dot they pass.  Each
    # branch points at a perpendicular wire that ideally another seed
    # walks.  When no other seed lands on that wire (e.g. busbar branches
    # leading to label-only positions), it stays unfollowed.  Pass 2
    # generates new seeds at every untraced branch position and runs
    # them.  Cheap (~10 ms diagnostic + 50-200 ms per follow-up trace),
    # most sheets generate 0-3 follow-ups.
    primary_results = (cb_results + msp_results + dbk_results + mov_results
                       + cont_results + cr_results + esr_results + pb_results + xref_results
                       + term_results + pe_results + busbar_results
                       + pew_results + ct_results)
    pass2_results = _trace_untraced_branches(
        primary_results, binary, ch, mute_zones)
    print_summary('PASS 2 (branch follow-up)', pass2_results)

    # === Render combined visualization ===
    vis = img.copy()
    for r in cb_results:
        # label is e.g. "L1_top" or "CB10A_L1_top" — last two tokens
        # always identify pole and side
        parts = r['label'].split('_')
        wire = parts[-2] if len(parts) >= 2 else 'L1'   # L1/L2/L3/C1
        side = parts[-1] if parts else 'top'            # top/bot
        color = CB_COLORS.get(wire, (200, 200, 200))
        thickness = 4 if side == 'top' else 2
        draw_result(vis, r, color, thickness)
    for r in msp_results:
        # label is "MSP11_L1_top" or similar
        parts = r['label'].split('_')
        wire = parts[-2] if len(parts) >= 2 else 'L1'
        side = parts[-1] if parts else 'top'
        # share the CB palette so MSP traces blend with CB traces
        color = CB_COLORS.get(wire, (180, 180, 220))
        thickness = 4 if side == 'top' else 2
        draw_result(vis, r, color, thickness)
    for r in dbk_results:
        # label is "DBK1_L1_top" or "DBK1_L1_bot_a"
        parts = r['label'].split('_')
        wire = parts[1] if len(parts) > 1 else 'L1'   # L1/L2/L3
        side = parts[2] if len(parts) > 2 else 'top'  # top/bot
        color = CB_COLORS.get(wire, (180, 180, 220))
        thickness = 4 if side == 'top' else 2
        draw_result(vis, r, color, thickness)
    for r in mov_results:
        # label is "MOV1_L1_top" or "MOV1_PE_bot"
        parts = r['label'].split('_')
        wire = parts[1] if len(parts) > 1 else 'L1'
        side = parts[2] if len(parts) > 2 else 'top'
        color = CB_COLORS.get(wire, (180, 180, 220))
        thickness = 4 if side == 'top' else 2
        draw_result(vis, r, color, thickness)
    for r in cont_results:
        # label is "CONT10_L1_top" or similar
        parts = r['label'].split('_')
        wire = parts[1] if len(parts) > 1 else 'L1'
        side = parts[2] if len(parts) > 2 else 'top'
        color = CB_COLORS.get(wire, (180, 180, 220))
        thickness = 4 if side == 'top' else 2
        draw_result(vis, r, color, thickness)
    for r in cr_results:
        # label is "CR25_L1_top" or similar
        parts = r['label'].split('_')
        wire = parts[1] if len(parts) > 1 else 'L1'
        side = parts[2] if len(parts) > 2 else 'top'
        color = CB_COLORS.get(wire, (180, 180, 220))
        thickness = 4 if side == 'top' else 2
        draw_result(vis, r, color, thickness)
    for r in esr_results:
        # label is "ESR1_L1_top" / "ESR3_L1_bot"
        parts = r['label'].split('_')
        wire = parts[1] if len(parts) > 1 else 'L1'
        side = parts[2] if len(parts) > 2 else 'top'
        color = CB_COLORS.get(wire, (180, 180, 220))
        thickness = 4 if side == 'top' else 2
        draw_result(vis, r, color, thickness)
    for r in pb_results:
        kind = r['label'].split('_')[-1]     # top, right, bottom
        color = PB_COLORS.get(kind, (200, 200, 200))
        draw_result(vis, r, color, 4)
    for r in xref_results:
        kind = r['label'].split('_')[-1]     # left, right, top, bottom
        color = XREF_COLORS.get(kind, (200, 200, 200))
        draw_result(vis, r, color, 3)
    for r in term_results:
        kind = r['label'].split('_')[-1]     # up, down, left, right
        color = TERM_COLORS.get(kind, (200, 200, 200))
        draw_result(vis, r, color, 2)
    for r in pe_results:
        kind = r['label'].split('_')[-1]
        color = PE_COLORS.get(kind, (200, 200, 200))
        draw_result(vis, r, color, 3)
    for r in busbar_results:
        kind = r['label'].split('_')[-1]
        color = PE_COLORS.get(kind, (200, 200, 200))
        draw_result(vis, r, color, 3)
    for r in pew_results:
        # Slightly different shade to distinguish wire-label traces from
        # terminal PE traces.
        draw_result(vis, r, (50, 200, 255), 3)
    for r in ct_results:
        kind = r['label'].split('_')[-1]
        color = CT_COLORS.get(kind, (200, 200, 200))
        draw_result(vis, r, color, 3)
    # Pass-2 follow-up traces — distinct color so they're visible on
    # a white-background schematic.  Lime green (BGR) stands out
    # without colliding with the CB/MSP family colors.  Also draw a
    # filled green circle at each pass-2 seed start (the dot they
    # were spawned from).
    for r in pass2_results:
        draw_result(vis, r, (0, 200, 0), 3)  # lime green
        # Seed-start marker so user can see where pass-2 fired from
        if r.get('paths') and r['paths'][0]:
            sp0 = r['paths'][0]
            if sp0:
                sx, sy = sp0[0]
                cv2.circle(vis, (int(sx), int(sy)), 8, (0, 200, 0), -1)
                cv2.circle(vis, (int(sx), int(sy)), 9, (0, 0, 0), 1)

    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(args.output, vis)
    print(f'\nSaved: {args.output}')

    if args.segments_json:
        segments = []
        for r in cb_results:      segments.append(result_to_segment(r, 'CB'))
        for r in msp_results:     segments.append(result_to_segment(r, 'MSP'))
        for r in dbk_results:     segments.append(result_to_segment(r, 'DBK'))
        for r in mov_results:     segments.append(result_to_segment(r, 'MOV'))
        for r in cont_results:    segments.append(result_to_segment(r, 'CONT'))
        for r in esr_results:     segments.append(result_to_segment(r, 'ESR'))
        for r in cr_results:      segments.append(result_to_segment(r, 'CR'))
        for r in pb_results:      segments.append(result_to_segment(r, 'PB'))
        for r in xref_results:    segments.append(result_to_segment(r, 'XREF'))
        for r in term_results:    segments.append(result_to_segment(r, 'TERM'))
        for r in pe_results:      segments.append(result_to_segment(r, 'PE'))
        for r in busbar_results:  segments.append(result_to_segment(r, 'PE_BUSBAR'))
        for r in pew_results:     segments.append(result_to_segment(r, 'PE_WIRE_LABEL'))
        for r in ct_results:      segments.append(result_to_segment(r, 'CT'))
        for r in pass2_results:   segments.append(result_to_segment(r, 'PASS2_BRANCH'))
        out_path = Path(args.segments_json)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, 'w') as f:
            json.dump({
                'image':    args.image,
                'width':    img.shape[1],
                'height':   img.shape[0],
                'segments': segments,
            }, f)
        print(f'Saved: {out_path}  ({len(segments)} segments)')


if __name__ == '__main__':
    main()
