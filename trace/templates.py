#!/usr/bin/env python3
"""
Symbol templates — anchor labels in the OCR CSV and resolve seeds + boxes.

A template defines a symbol type (CB, PB, ...) by:
  - the label text we look for in the OCR (e.g. "-CB1", or any "-PB*")
  - a bounding box, in offsets relative to the label center
  - a set of named wire seeds, each with (dx, dy, direction)

To use:
    anchors = load_text_anchors('extraction_results/10_sheet_101_text_500dpi.csv')
    seeds = get_all_seeds(anchors)   # → flat dict {seed_name: (x, y, dir)}

Then `seeds['L1_top']`, `seeds['PB1_right']`, etc.

The offsets here came from the user's annotated drawings:
    ~/Desktop/noell/annotations/10_sheet_101_500dpi_CB template.png
    ~/Desktop/noell/annotations/10_sheet_101_500dpi_PB_template.png
"""
import csv
import re
import numpy as np

from crosshair_tracer import DOT_FILL_THRESHOLD, DOT_RADIUS

# =============================================================================
# Templates
# =============================================================================
#
# Box format: (dx_left, dy_top, dx_right, dy_bot)  — relative to label CENTER
# Seeds: dict of seed_name → (dx, dy, direction)

# Legacy: kept for back-compat with trace_cb_seeds.py and any older
# scripts. Same data is now also in CB_FAMILY['variants'][0].
CB_TEMPLATE = {
    'label_text': '-CB1',
    'box': (88, 20, 302, 109),
    'seeds': {
        'L1_top': (131,  19, 'up'),
        'L1_bot': (132, 108, 'down'),
        'L2_top': (197,  19, 'up'),
        'L2_bot': (197, 108, 'down'),
        'L3_top': (263,  19, 'up'),
        'L3_bot': (264, 108, 'down'),
    },
}

# CB family: matches any -CB<digits>[A] label across sections.  Each
# variant is one geometry; the resolver picks the variant whose pins
# best snap onto real wires.  Add new variants here when a sheet
# appears with a different terminal count or layout — no other code
# needs to change.
#
# Pin offsets are measured from the OCR label center (cx, cy).
# Verified on:
#   sheet 11/1   -CB1   (8-pin with C1/A1 aux)        → cb1_with_aux
#   sheet 11/5   -CB10A (8-pin with C1/A1 aux)        → cb1_with_aux
#   sheet 11/5   -CB10  (8-pin, label 14 px wider)    → cb1_with_aux (snap absorbs)
#   sheet 10/101 -CB1   (6-pin, no aux contacts)      → cb1_simple
#   sheet 11/7   -CB1, -CB2 (5-pin: 2 phases + aux)   → cb_2pole_with_aux
CB_FAMILY = {
    'label_regex': r'^-CB[0-9]+[A-Z]?$',     # -CB1, -CB10, -CB10A, -CB47B...
    'variants': [
        {
            'name': 'cb1_with_aux',
            'seeds': {
                'L1_top': (165,  12, 'up'),
                'L2_top': (231,  12, 'up'),
                'L3_top': (297,  12, 'up'),
                'C1_top': (426,  11, 'up'),
                'L1_bot': (165, 120, 'down'),
                'L2_bot': (230, 123, 'down'),
                'L3_bot': (297, 123, 'down'),
                'C1_bot': (426, 123, 'down'),
            },
        },
        {
            'name': 'cb1_simple',
            'seeds': {
                'L1_top': (131,  19, 'up'),
                'L2_top': (197,  19, 'up'),
                'L3_top': (263,  19, 'up'),
                'L1_bot': (132, 108, 'down'),
                'L2_bot': (197, 108, 'down'),
                'L3_bot': (264, 108, 'down'),
            },
        },
        {
            # 2-pole CB with auxiliary contact (sheet 11/7 -CB1, -CB2).
            # Two main phases L1/L2 ~131 px apart, plus an aux contact
            # column ~262 px past L1 (only emerges below the device,
            # so no C1_top seed).  Pin offsets calibrated from x-axis
            # vertical-wire probes at y = cy ± (60..200).
            'name': 'cb_2pole_with_aux',
            'seeds': {
                'L1_top': (130,  12, 'up'),
                'L2_top': (261,  12, 'up'),
                'L1_bot': (130, 120, 'down'),
                'L2_bot': (261, 120, 'down'),
                'C1_bot': (393, 120, 'down'),
            },
        },
        {
            # 1-pole CB (sheet 11/15 -CB32, -CB33, -CB34, -CB35).
            # Single phase wire passing through a small switch symbol
            # with terminals labelled 1 (top) and 2 (bottom).  The OCR
            # label "-CBxx" sits to the LEFT of the device body, with
            # a rating tag ("6A", "10A", ...) below it — neither
            # interferes with wire seeding.  Body spans y=cy+45..cy+85
            # (~40 px tall); seeds land well outside that range on
            # clean wire.  Pin offset calibrated from x-axis vertical-
            # wire probes around CB32-35 (wire dx = +153..+155).
            'name': 'cb_1pole',
            'seeds': {
                'L1_top': (154,  -50, 'up'),
                'L1_bot': (154, +150, 'down'),
            },
        },
    ],
}

# MSP family: 3-phase motor protector with auxiliary contact stack.
# Verified on:
#   sheet 11/1   -MSP11  (10-pin: 3 main + 4 aux)        → msp_10pin
#   sheet 11/8   -MSP14, -MSP15 (same geometry)          → msp_10pin
#   sheet 11/8   -MSP14A (label 44 px wider, cx shifted) → msp_10pin_wide_label
MSP_FAMILY = {
    'label_regex': r'^-MSP[0-9]+[A-Z]?$',
    'variants': [
        {
            'name': 'msp_10pin',
            'seeds': {
                'L1_top': (298,  44, 'up'),
                'L2_top': (366,  42, 'up'),
                'L3_top': (431,  43, 'up'),
                'A1_top': (562,  43, 'up'),
                'A2_top': (694,  44, 'up'),
                'A1_mid': (562, 156, 'down'),
                'A2_mid': (694, 154, 'down'),
                'L1_bot': (298, 327, 'down'),
                'L2_bot': (365, 328, 'down'),
                'L3_bot': (431, 327, 'down'),
            },
        },
        {
            # MSP14A on sheet 11/8 has the same physical device body as
            # MSP11/MSP14/MSP15 but a 44 px wider label bbox (the trailing
            # "A" character).  This shifts label cx ~22 px right of the
            # body's true center, putting all pin offsets ~27 px greater
            # than msp_10pin's calibration.  Pins themselves are at the
            # exact same intra-device spacing — only the label-relative
            # offset differs.  Pin offsets calibrated from vertical-wire
            # probes around MSP14A (cx=1706, cy=1637).
            'name': 'msp_10pin_wide_label',
            'seeds': {
                'L1_top': (325,  44, 'up'),
                'L2_top': (390,  42, 'up'),
                'L3_top': (456,  43, 'up'),
                'A1_top': (588,  43, 'up'),
                'A2_top': (718,  44, 'up'),
                'A1_mid': (588, 156, 'down'),
                'A2_mid': (718, 154, 'down'),
                'L1_bot': (325, 327, 'down'),
                'L2_bot': (390, 328, 'down'),
                'L3_bot': (456, 327, 'down'),
            },
        },
    ],
}

# DBK family: harmonic suppressor / distribution block.  Phase pins on
# top, more on bottom — exact geometry varies by variant.
# Verified on:
#   sheet 11/1   -DBK1  (9-pin:  3 in + 6 out paired, wide spacing)  → dbk_9pin
#   sheet 11/7   -DBK1  (6-pin:  3 in + 3 out, compressed spacing)   → dbk_6pin_compressed
#   sheet 11/10  -DBK1  (6-pin:  3 in + 3 out, wide spacing)         → dbk_6pin_wide
#   sheet 11/10  -DBK2  (9-pin:  6 in paired + 3 out, FLIPPED)       → dbk_9pin_flipped
#   sheet 11/10  -DBK3  (6-pin:  3 in + 3 out, compressed spacing)   → dbk_6pin_compressed
DBK_FAMILY = {
    'label_regex': r'^-DBK[0-9]+[A-Z]?$',
    'variants': [
        {
            'name': 'dbk_9pin',
            'seeds': {
                'L1_top':   (183,    0, 'up'),
                'L2_top':   (380,   +1, 'up'),
                'L3_top':   (547,   +1, 'up'),
                'L1_bot_a': (151, +125, 'down'),
                'L1_bot_b': (221, +127, 'down'),
                'L2_bot_a': (350, +130, 'down'),
                'L2_bot_b': (414, +130, 'down'),
                'L3_bot_a': (512, +129, 'down'),
                'L3_bot_b': (579, +131, 'down'),
            },
        },
        {
            # Sheet 11/7 -DBK1 is taller (label sits at body's vertical
            # center, wires emerge ~60 px above and ~150 px below) and
            # has only 3 outputs — no a/b split-pair fan-out.  Phase
            # spacing is also tighter: ~132 px vs 197 px on 11/1.
            # Pin offsets calibrated from vertical-wire probes at y =
            # cy ± 60..200.
            'name': 'dbk_6pin_compressed',
            'seeds': {
                'L1_top': (184,  -50, 'up'),
                'L2_top': (316,  -50, 'up'),
                'L3_top': (447,  -50, 'up'),
                'L1_bot': (184, +120, 'down'),
                'L2_bot': (316, +120, 'down'),
                'L3_bot': (447, +120, 'down'),
            },
        },
        {
            # Sheet 11/10 -DBK1 is a 6-pin (3 in + 3 out) device but
            # uses the WIDE phase spacing (~197 px) of dbk_9pin instead
            # of dbk_6pin_compressed's tighter 132 px.  Same outline
            # height as dbk_9pin.  Pin offsets calibrated from probes
            # at sheet 11/10 cx=599, cy=1405.
            'name': 'dbk_6pin_wide',
            'seeds': {
                'L1_top': (183,    0, 'up'),
                'L2_top': (382,   +1, 'up'),
                'L3_top': (545,   +1, 'up'),
                'L1_bot': (183, +130, 'down'),
                'L2_bot': (382, +130, 'down'),
                'L3_bot': (545, +130, 'down'),
            },
        },
        {
            # Sheet 11/10 -DBK2 has paired inputs on TOP (2 per phase,
            # 6 wires total) and combined outputs on BOTTOM (3 wires,
            # one per phase) — exactly flipped from dbk_9pin's 3-top
            # / 6-bot layout.  Each input pair is ~67 px apart, the
            # left of the pair aligns with the bottom output column.
            # Pin offsets calibrated at sheet 11/10 cx=595, cy=1045.
            'name': 'dbk_9pin_flipped',
            'seeds': {
                'L1_top_a': (187,    0, 'up'),
                'L1_top_b': (254,    0, 'up'),
                'L2_top_a': (386,   +1, 'up'),
                'L2_top_b': (451,   +1, 'up'),
                'L3_top_a': (549,   +1, 'up'),
                'L3_top_b': (616,   +1, 'up'),
                'L1_bot':   (187, +130, 'down'),
                'L2_bot':   (386, +130, 'down'),
                'L3_bot':   (549, +130, 'down'),
            },
        },
    ],
}

# MOV family: metal oxide varistor (overvoltage / surge protector).
# Three phase inputs at top, single combined output to PE-busbar at
# bottom (only one bot dot annotated — the others are tied via PE).
# Verified on:
#   sheet 11/1   -MOV1  (4-pin: 3 in + 1 out)         → mov_4pin
MOV_FAMILY = {
    'label_regex': r'^-MOV[0-9]+[A-Z]?$',
    'variants': [
        {
            'name': 'mov_4pin',
            'seeds': {
                'L1_top': (253,  -3, 'up'),
                'L2_top': (557,  -3, 'up'),
                'L3_top': (848,  -3, 'up'),
                'PE_bot': (557, +330, 'down'),
            },
        },
    ],
}

# CONT family: 3-pole power contactor.  Three phase wires enter from
# above and exit below, no auxiliary contacts on the main body itself
# (separate aux blocks are drawn as their own devices).  OCR routinely
# glues the device label with its cabinet modifier — '-CONT10' becomes
# '-CONT10+E13' as a single token — so the regex is permissive.
# Verified on:
#   sheet 11/8   -CONT10+E13   (6-pin: 3 in + 3 out)    → cont_3pole
#   sheet 11/8   -CONT24+E13   (same geometry)          → cont_3pole
#   sheet 11/8   -CONT22+E13   (same geometry)          → cont_3pole
CONT_FAMILY = {
    'label_regex': r'^-CONT[0-9]+(?:\+E[0-9]+)?$',
    'variants': [
        {
            'name': 'cont_3pole',
            'seeds': {
                'L1_top': (154,  -15, 'up'),
                'L2_top': (220,  -15, 'up'),
                'L3_top': (285,  -15, 'up'),
                'L1_bot': (154, +120, 'down'),
                'L2_bot': (220, +120, 'down'),
                'L3_bot': (285, +120, 'down'),
            },
        },
    ],
}

# CR family: contact relay.  Contact relays can be multi-pole (each
# pole is a separate contact-pair body, with terminals numbered 13/14,
# 23/24, 33/34, ...) — this first example (sheet 11/14 -CR25) is just
# the single-pole case.  Add a new variant when a multi-pole CR
# appears, calibrating pin dx/dy from vertical-wire probes the same
# way the CB family does.
#
# Geometry of cr_contact (single-pole): label "-CRxx" sits to the
# LEFT of the body, terminals labelled 13 (top) and 14 (bottom).
# Body is a pair of horizontal pads with a small gap (the open
# contact) instead of a switch hinge.  A "/<sheet>.<item>" cross-
# reference often sits below the label, harmless.
# Verified on:
#   sheet 11/14  -CR25  (wire dx = +120)            → cr_contact
CR_FAMILY = {
    'label_regex': r'^-CR[0-9]+[A-Z]?$',
    'variants': [
        {
            'name': 'cr_contact',
            'seeds': {
                # Bot at dy=+135 lands on clean wire between the
                # contact body (ends ~cy+55) and the pin-number
                # label below the contact (~cy+150..+170).  Earlier
                # dy=+150 landed ON the label row, causing
                # find_center to drift into a light gap between the
                # wire and label glyphs → trace died as stub_end.
                # Verified on sheet 11/19 CR102 and CR103.
                'L1_top': (120,  -50, 'up'),
                'L1_bot': (120, +135, 'down'),
            },
        },
    ],
}

# ESR family: emergency-stop / safety-relay AUX CONTACTS.
#
# Each safety relay (Siemens 3TK28/3TK29 series, drawn as a rectangle
# with internal LT lamps + L+/X1/X3/X4/X5/L-/PE/Y1/Y2 pins) has its
# label "-ESRn" at the LEFT of the device body, with the model number
# (e.g. "3TK28 07") immediately to the right.  OCR usually GLUES the
# model number into the label text, producing strings like
# "-ESR23TK2923" — which do NOT match the regex below and are
# correctly skipped.
#
# However, the AUX CONTACTS of an ESR are re-drawn elsewhere on the
# sheet as simple single-pole contact pairs (just a label "-ESRn" +
# pin numbers like X7/X8 on a vertical wire with a contact symbol).
# Those labels are clean ("-ESR1", "-ESR3") and match the regex.
# Their geometry is identical to the CR family's `cr_contact`
# variant (wire dx=+120 from label cx, contact body around cy).
#
# Safety net: when the regex DOES match an ESR housing label (e.g.
# the clean "-ESR1" on the big safety relay), `resolve_family_template`
# scores the variant by how many pins snap to NARROW vertical wires.
# Housing-interior positions land on wide outline bars or label
# glyphs (failing `_on_narrow_vertical_wire`), so the variant scores
# below `min_hit_ratio=0.7` and gets rejected with no seeds.  Only
# the aux-contact instances (both pins on a narrow vertical wire)
# survive.  This is the "if both seeds don't trace, do not trace —
# it's the housing boundary" rule the user defined.
#
# Verified on:
#   sheet 11/19  -ESR3 (top-left contact)   wire dx = +122 → esr_contact
#   sheet 11/19  -ESR1 (middle contact)     wire dx = +118 → esr_contact
ESR_FAMILY = {
    'label_regex': r'^-ESR[0-9]+[A-Z]?$',
    'variants': [
        {
            'name': 'esr_contact',
            'seeds': {
                # Bot at +135 (not +150): the pin-number label below
                # the contact sits at ~cy+150..+170, so +135 lands
                # on clean wire just past the contact body and just
                # above the label.  Verified on sheet 11/19 ESR1,
                # ESR2, ESR3 aux contacts.
                'L1_top': (120,  -50, 'up'),
                'L1_bot': (120, +135, 'down'),
            },
        },
    ],
}

PB_TEMPLATE = {
    'label_prefix': '-PB',   # matches -PB1, -PB2, ...
    'box': (86, 8, 334, 127),
    'seeds': {
        'top':    (201,  12, 'up'),     # vertical wire above PB body
        'right':  (329,  97, 'right'),  # horizontal ground branch (dashed)
        'bottom': (200, 121, 'down'),   # vertical wire below PB body
    },
}

# Cross-reference labels like `=61/33.3` (cross-section) or `/102.3`
# (same-section). Unlike CB/PB, xref seeds are bbox-relative because the
# text length varies, so the seed position depends on the label's own
# bounding box, not a fixed pixel offset.
#
#   Horizontal labels: wire enters from left or right (rarely both).
#     → seed at (bbox.left - margin, cy) going left
#     → seed at (bbox.right + margin, cy) going right
#
#   Vertical labels: wire enters from top, bottom, or both.
#     → seed at (cx, bbox.top - margin) going up
#     → seed at (cx, bbox.bottom + margin) going down
#
# Both sides are always generated. An empty side will dead-end fast in
# the tracer (no wire found by find_center), which is harmless.
XREF_TEMPLATE = {
    # True cross-references only: =<section>/<address> or
    # /<address> (same-section).  Compound identifiers like
    # =11+E3-CBB1:11 are terminal-ID labels, not cross-refs —
    # they don't point to another sheet and should not generate
    # XREF seeds.  The `+` after the section number is the
    # distinguishing marker.
    'label_regex': r'^(=\d+/|/\d)',  # =61/33.3, =11/1.2, /102.3
    'bbox_margin': 15,                # pixels outside bbox to place the seed
}

# Terminal labels — small numeric or letter+digit tags next to terminal
# circles on component bodies (e.g. PB1 terminals 13/14, MPM1 connector
# terminals 15-18, CB1 phase labels V1/V3).
#
# Seeds are generated in all four directions (up/down/left/right) at
# bbox_margin distance, because the wire exit direction depends on the
# host component's layout and can't be inferred from the label text.
# Empty directions dead-end fast in the tracer (harmless).
TERMINAL_TEMPLATE = {
    'label_regexes': (
        r'^\d{1,3}$',                # digit-only: 1, 2, 13, 14, 100
        r'^[A-Za-z]\d{1,2}$',        # letter+digit: V1, L2, K3
        r'^\d[uvwpUVWP]$',           # digit + u/v/w/p (case-insensitive): 2u, 2W, 4U, 3P
    ),
    'bbox_margin': 15,
}

# Protective-earth (ground) labels. Plain PE has vertical wires entering
# from above and below. Same 4-directional seed strategy as terminals —
# empty directions dead-end fast. PE is the only template kind allowed
# to trace dashed ground wires (passed to trace_slope as allow_dashed).
PE_TEMPLATE = {
    'label_regex': r'^PE$',
    'bbox_margin': 15,
    'allow_dashed': True,
}

# PE-busbar labels sit above the horizontal ground bus. The actual
# junction dot is offset (+96, +27) from the label center (right of the
# label, just below it) — confirmed by user annotation on sheet 101.
# From that dot, wires may go out in any of the 4 directions. Single
# seed origin (the dot), 4-directional from there.
PE_BUSBAR_TEMPLATE = {
    'label_regex': r'^PE-busbar$',
    'dot_offset': (96, 27),        # from label center to the actual dot
    'seed_radius': 18,             # pixels from the dot to each 4-way seed
    'allow_dashed': True,
}

# Wire labels ending in PE (e.g. 10HTR1PE, -Q1:PE). Unlike plain PE
# terminals or PE-busbar, these sit NEXT TO the ground wire they name —
# not at a dot. The wire may be solid (vertical, to the side of the
# label) or dashed (horizontal, below the label).
#
# Detection: scan outward from the label bbox in up to 4 directions to
# find the nearest narrow wire. The first hit determines the wire's
# axis (scanning down/up finds a horizontal wire; scanning left/right
# finds a vertical wire). Place TWO seeds at the snapped wire position,
# one tracing each direction along the wire's axis.
PE_WIRE_LABEL_TEMPLATE = {
    'label_regex': r'^(?!PE$|PE-busbar$)[A-Za-z0-9\-:]+PE$',
    'bbox_margin':   22,   # start the scan well past text residue
                           # (serifs, periods, tail strokes near the bbox edge)
    'snap_max_scan': 80,
    # When scanning for the nearest wire, try these directions in order.
    # Bias toward "down" and "right" because in standard layouts the
    # label sits above/left of its wire.
    'scan_order':    ('down', 'right', 'up', 'left'),
    'allow_dashed':  True,
}

# Current transformers (CTs). Each -CT* label has two horizontal
# secondary wires (K/k outputs) at consistent y-offsets from the label
# center — one above (dy=-25), one below (dy=+22). Seeds go on those
# wires heading RIGHT (into MPM1).
#
# Detection strategy: scan the expected row within a search window to
# the right of the label and find the leftmost long horizontal dark run.
# Seed is placed at the middle of that run. This "finds the coil sign"
# by detecting the CT's secondary-output wire pattern directly —
# sidesteps coil-symbol detection which is far less reliable.
#
# Wobble detection (find_coil_wobble) is available as a fallback for
# sheets where the horizontal-wire detection fails, e.g. if secondary
# wires aren't drawn in the standard way.
CT_TEMPLATE = {
    'label_regex': r'^-CT\d$',   # matches -CT1, -CT2, -CT3, ...
    'seed_dy_up': -25,            # from label center to secondary wire (top)
    'seed_dy_down': 22,           # from label center to secondary wire (bot)
    'seed_y_tolerance': 2,        # try ±this many px if exact y misses
    'search_dx': (100, 400),      # x range to scan for wire (right of label)
    'min_wire_length': 30,        # min horizontal run length to call it a wire
    'allow_dashed': False,
    'short_arm': True,            # short-range arm (3-10 px perp) catches
                                  # close corners, e.g. CT secondary meeting
                                  # a bus only 6-8 px away — outside the
                                  # default 14-px arm dead-zone.
}


# =============================================================================
# OCR CSV loader
# =============================================================================

def load_text_anchors(csv_path):
    """
    Parse OCR CSV → list of dicts with text + center coordinates.

    Supports both the original schema (with a `text` column) and the new
    merged-paragraphs schema emitted by the friendly-mendel pipeline
    (with `text_nospace` / `text_joined` columns). When the new schema
    is used, a leading `*` (an Excel-formula guard on `=...` cross-refs)
    is stripped automatically.
    """
    anchors = []
    with open(csv_path, 'r') as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames or []
        use_nospace = 'text_nospace' in fieldnames
        has_orient = 'orientation' in fieldnames
        has_fuzz   = 'fuzz_corrected' in fieldnames
        for row in reader:
            if use_nospace:
                text = row['text_nospace'].strip()
                if text.startswith('*'):
                    text = text[1:]
            else:
                text = row['text'].strip()
            fuzz = (row.get('fuzz_corrected') or '').strip() if has_fuzz else ''
            # Rule N strips a leading 'I' that was actually a thin vertical
            # wire stroke abutting the label glyph. When that happens, the
            # label sits ON a vertical wire — encode this so terminal
            # resolvers can suppress horizontal seeds.
            on_vert_wire = bool(fuzz and '->' in fuzz
                                and fuzz.split('->')[0].startswith('I')
                                and not fuzz.split('->')[1].startswith('I'))
            anchors.append({
                'sheet':  row['sheet'],
                'text':   text,
                'x':      int(row['x']),
                'y':      int(row['y']),
                'width':  int(row['width']),
                'height': int(row['height']),
                'cx':     int(row['center_x']),
                'cy':     int(row['center_y']),
                'orient': row['orientation'] if has_orient else 'horizontal',
                'fuzz_corrected': fuzz,
                'on_vert_wire':   on_vert_wire,
            })
    return anchors


def find_anchors(anchors, label_text):
    """All anchors with exact text match."""
    return [a for a in anchors if a['text'] == label_text]


def find_anchors_by_prefix(anchors, prefix, max_len=6):
    """All anchors whose text starts with prefix and is short (label-like)."""
    return [a for a in anchors
            if a['text'].startswith(prefix) and len(a['text']) <= max_len]


def find_anchors_by_regex(anchors, pattern):
    """All anchors whose text matches the given regex (re.match, not fullmatch)."""
    rx = re.compile(pattern)
    return [a for a in anchors if rx.match(a['text'])]


def find_anchors_by_any_regex(anchors, patterns):
    """All anchors whose text matches any of the given regex patterns."""
    compiled = [re.compile(p) for p in patterns]
    return [a for a in anchors if any(rx.match(a['text']) for rx in compiled)]


# Terminals that sit on the same horizontal row are usually mounted on
# a shared boundary/bus. Horizontal seeds from any of them would ride
# along the boundary and hit all the other terminals, so we only emit
# vertical (up/down) seeds when an anchor lives on one of these rows.
SHARED_ROW_TOL = 15       # anchors within ±15px are considered same-y.
                          # Earlier 5 was too tight: single-digit pin
                          # labels and multi-char letter+digit labels
                          # on the SAME housing row often OCR with cy
                          # values 10-15 px apart (the digit's tighter
                          # bbox centers higher than "X1"/"A1" etc.).
                          # Sheet 11/19 ESR3 housing top row had "9","2"
                          # at cy=1096-1097 and "X5","X1","X3","A1","X4"
                          # at cy=1110-1112 — visually the same row but
                          # split into two sub-3 groups by tol=5, so
                          # shared-row never fired and T_2__2_left
                          # walked the housing perimeter as a lasso.
SHARED_ROW_MIN_COUNT = 3  # 3+ anchors at same y → treat as boundary row


def find_shared_row_ys(anchors, tol=SHARED_ROW_TOL, min_count=SHARED_ROW_MIN_COUNT):
    """
    Group anchors by y (within ±tol) and return the set of cy values
    belonging to any group with at least `min_count` members.
    These are the "boundary rows" — terminal labels sharing one of
    these y values only get up/down seeds, not left/right.
    """
    sorted_anchors = sorted(anchors, key=lambda a: a['cy'])
    shared = set()
    current = []
    for a in sorted_anchors:
        if not current or a['cy'] - current[-1]['cy'] <= tol:
            current.append(a)
        else:
            if len(current) >= min_count:
                for x in current:
                    shared.add(x['cy'])
            current = [a]
    if len(current) >= min_count:
        for x in current:
            shared.add(x['cy'])
    return shared


def _collect_terminal_like_anchors(anchors):
    """All anchors that count toward shared-row detection: TERM + PE."""
    term_matches = find_anchors_by_any_regex(anchors, TERMINAL_TEMPLATE['label_regexes'])
    pe_matches   = find_anchors_by_regex(anchors, PE_TEMPLATE['label_regex'])
    return term_matches + pe_matches


def find_dense_label_zones(anchors, min_count=6, min_x_span=400,
                           y_tol=5, y_padding=8):
    """
    Detect regions where vertical-orientation labels cluster densely
    along a common y.  Each detected zone is a rectangle in image
    space; a trace whose current position falls inside a zone will
    have corner and dot event detection muted, because width-bumps and
    dot-fills in dense text areas are almost always caused by letter
    strokes from neighbour labels, not real wire features.

    A cluster qualifies as a zone when:
      - at least `min_count` vertical-orientation anchors share the
        same `cy` within ±`y_tol` px
      - the cluster spans at least `min_x_span` px in x

    The zone rectangle covers the union of the member anchors' bboxes
    in x and y, padded by `y_padding` above and below.

    Returns a list of (x_lo, x_hi, y_lo, y_hi) tuples.  Empty list if
    nothing qualifies.
    """
    # Treat the anchor as vertical when the OCR-reported orient says so,
    # OR when the bbox is clearly tall (≥1.5× taller than wide and
    # ≥40 px tall).  Same threshold used by XREF, TERMINAL, and
    # PE_WIRE_LABEL for consistency; catches OCR-glued/misoriented
    # tall tokens without misclassifying small square-ish single-
    # char labels.
    def _is_vertical(a):
        if a.get('orient') == 'vertical':
            return True
        h, w = a['height'], a['width']
        return h >= 40 and h >= w * 1.5
    vertical = [a for a in anchors if _is_vertical(a)]
    if not vertical:
        return []
    sorted_by_cy = sorted(vertical, key=lambda a: a['cy'])
    clusters = []
    current = []
    for a in sorted_by_cy:
        if not current or a['cy'] - current[-1]['cy'] <= y_tol:
            current.append(a)
        else:
            if len(current) >= min_count:
                clusters.append(current)
            current = [a]
    if len(current) >= min_count:
        clusters.append(current)

    zones = []
    for members in clusters:
        xs_lo = min(m['x'] for m in members)
        xs_hi = max(m['x'] + m['width'] for m in members)
        if (xs_hi - xs_lo) < min_x_span:
            continue
        ys_lo = min(m['y'] for m in members) - y_padding
        ys_hi = max(m['y'] + m['height'] for m in members) + y_padding
        zones.append((xs_lo, xs_hi, ys_lo, ys_hi))
    return zones


# =============================================================================
# Template resolution
# =============================================================================

def resolve_template(template, anchor):
    """Apply template offsets to an anchor → dict with absolute box + seeds."""
    cx, cy = anchor['cx'], anchor['cy']
    bl, bt, br, bb = template['box']
    return {
        'anchor':     (cx, cy),
        'label_text': anchor['text'],
        'box':        (cx + bl, cy + bt, cx + br, cy + bb),
        'seeds': {
            name: (cx + dx, cy + dy, d)
            for name, (dx, dy, d) in template['seeds'].items()
        },
    }


def resolve_family_template(family, anchor, binary,
                            min_hit_ratio=0.7, snap_radius=25,
                            forward_reach=25):
    """
    Resolve a multi-variant device family (CB, MSP, ...) against one
    OCR anchor.  For each variant, project its pin offsets from the
    label center and snap each predicted seed laterally to the nearest
    narrow vertical wire within `snap_radius` px (the symmetric
    tolerance the user requested — absorbs label-width variations).
    `forward_reach` lets the snap step further along the trace
    direction (e.g., past a truncated wire edge) before giving up,
    but does NOT widen the lateral target — a wire 30 px sideways
    will not be picked up.

    Score the variant by how many of its pins land on a wire pixel
    after snapping.  The variant with the highest hit count wins,
    provided it scores at least `min_hit_ratio` of its pin count
    (otherwise no variant fits and the device is treated as unknown
    — empty seeds).

    Variants in the family list should be ordered MOST-SPECIFIC first
    (e.g., 8-pin with aux before 6-pin simple) so a tie breaks toward
    the richer template, but the score-based selection makes order
    largely irrelevant.

    Returns a dict shaped like resolve_template's output, with a
    `variant` field naming the chosen variant.  If no variant scores
    above the threshold, returns an empty seeds dict and
    `variant=None` so the caller can log the device location without
    crashing.
    """
    cx, cy = anchor['cx'], anchor['cy']
    best_variant = None
    best_seeds = {}
    best_hits = -1

    def _hit(b, x, y):
        H, W = b.shape
        if not (0 <= y < H and 0 <= x < W):
            return False
        if b[y, x] > 0:
            return True
        # tiny tolerance — within ±2 px counts as on-wire
        win = b[max(0,y-2):y+3, max(0,x-2):x+3] > 0
        return int(win.sum()) >= 3

    best_ratio = -1.0
    best_avg_dist = float('inf')

    def _on_narrow_vertical_wire(b, x, y, max_width=20, min_height=20):
        """True if (x,y) is on a narrow column that extends vertically
        for at least `min_height` rows.  Wide bodies and short label
        glyphs are rejected.  This filters out false positives where
        a variant's pin prediction lands on a device-body outline or
        text glyph (wide horizontal mass) instead of a real wire."""
        H, W = b.shape
        if not (0 <= y < H and 0 <= x < W):
            return False
        if not b[y, x]:
            return False
        # Find cluster width at row y
        lo = x
        while lo > 0 and b[y, lo - 1]:
            lo -= 1
        hi = x
        while hi < W - 1 and b[y, hi + 1]:
            hi += 1
        if hi - lo + 1 > max_width:
            return False
        # Verify cluster persists vertically (a real wire extends for
        # tens to hundreds of rows; a glyph fragment doesn't).
        cnt = 1
        for dy in range(1, min_height + 5):
            if y - dy >= 0 and b[y - dy, x]:
                cnt += 1
            else:
                break
        for dy in range(1, min_height + 5):
            if y + dy < H and b[y + dy, x]:
                cnt += 1
            else:
                break
        return cnt >= min_height

    for variant in family['variants']:
        snapped = {}
        hits = 0
        total_hit_dist = 0.0
        for pin, (dx, dy, d) in variant['seeds'].items():
            sx, sy = cx + dx, cy + dy
            nx, ny = snap_seed_to_wire(binary, sx, sy, d,
                                       max_scan=forward_reach,
                                       perp_scan=snap_radius)
            snapped[pin] = (nx, ny, d)
            # A pin counts as a real hit only when the snapped position
            # is on a narrow VERTICAL wire (cluster ≤ 8 px wide and
            # extending ≥ 20 px tall).  This filters out hits that
            # land on label-glyph fragments or device-body outline
            # bars — those satisfy _hit but would dead-end the trace
            # immediately.
            if _on_narrow_vertical_wire(binary, nx, ny):
                hits += 1
                total_hit_dist += ((nx - sx) ** 2 + (ny - sy) ** 2) ** 0.5
        n = len(variant['seeds'])
        ratio = hits / n if n else 0.0
        avg_dist = (total_hit_dist / hits) if hits > 0 else float('inf')
        # Rank lexicographically by (hit_ratio, hits_when_clean, -avg_dist, hits):
        #   1) Higher hit ratio wins (variant covers more pins).
        #   2) On full-ratio ties: prefer the variant with MORE pins
        #      AS LONG AS its snap is clean (avg_dist <= CLEAN_DIST).
        #      A variant whose avg_dist exceeds CLEAN_DIST is likely
        #      snapping to label glyphs / neighbouring devices' wires
        #      and gets zero credit on this axis — falling back to the
        #      avg_dist tiebreaker.  This preserves the CB7 case
        #      (cb1_with_aux at avg_dist=23 loses to cb1_simple at
        #      avg_dist=4) while letting the richer 3-pole variant beat
        #      a coincidentally-close cb_1pole match (CB13: cb1_with_aux
        #      avg_dist=15 with 8 hits beats cb_1pole avg_dist=5 with 2).
        #   3) Then: smaller avg_dist wins.
        #   4) Final tiebreaker: raw hit count.
        CLEAN_DIST = 20.0
        clean_hits = hits if avg_dist <= CLEAN_DIST else 0
        best_clean_hits = (best_hits
                           if best_avg_dist <= CLEAN_DIST else 0)
        if ((ratio, clean_hits, -avg_dist, hits)
                > (best_ratio, best_clean_hits, -best_avg_dist, best_hits)):
            best_ratio = ratio
            best_avg_dist = avg_dist
            best_hits = hits
            best_variant = variant
            best_seeds = snapped

    n_pins = len(best_variant['seeds']) if best_variant else 0
    if n_pins == 0 or best_hits < min_hit_ratio * n_pins:
        # No variant clears the bar — emit no seeds, log the device
        # location only.  The caller can still record a graph node.
        return {
            'anchor':     (cx, cy),
            'label_text': anchor['text'],
            'variant':    None,
            'seeds':      {},
            'hit_count':  best_hits,
            'pin_count':  n_pins,
        }

    return {
        'anchor':     (cx, cy),
        'label_text': anchor['text'],
        'variant':    best_variant['name'],
        'seeds':      best_seeds,
        'hit_count':  best_hits,
        'pin_count':  n_pins,
    }


def resolve_xref_template(template, anchor, binary=None):
    """
    Xref seeds are bbox-relative. Seed positions come from the label's
    own bounding box and orientation. Always generates both sides —
    empty sides dead-end quickly in the tracer.

    If `binary` is provided, the seed's across-axis position (x for
    vertical labels, y for horizontal) is SNAPPED to the actual wire
    using `_find_continuous_dark_line`: scan within the bbox ± margin
    for the strongest dark line parallel to the seed direction. This
    matters on tightly-bundled cross-refs (like BUS 1) where the bbox
    center is often 2-5 px off the real wire column and the default
    seed lands on empty space.

    Falls back to bbox center if no strong line is found.
    """
    cx, cy = anchor['cx'], anchor['cy']
    bl = anchor['x']
    bt = anchor['y']
    br = bl + anchor['width']
    bb = bt + anchor['height']
    w = anchor['width']
    h = anchor['height']
    margin = template['bbox_margin']

    # Override OCR orient if bbox geometry strongly disagrees.  Google
    # Vision sometimes marks tall narrow labels (e.g. OCR-glued
    # multi-terminal paragraphs) as horizontal.  A bbox that is
    # clearly tall (≥1.5× taller than wide AND ≥40 px tall) is
    # vertical regardless of the CSV label.  Conservative thresholds
    # avoid flipping small square-ish single-char labels.
    is_horizontal = (anchor['orient'] == 'horizontal'
                     and not (h >= 40 and h >= w * 1.5))

    if is_horizontal:
        # Default: place both seeds at the label's cy. If a wire extends
        # past either bbox edge, snap that side's seed-y to the wire row.
        # Mirrors the above/below scan strategy used for vertical xrefs.
        # Scanning INSIDE the bbox doesn't work — the label glyphs there
        # contribute false dark pixels that drown out the actual wire.
        seed_y_left  = cy
        seed_y_right = cy
        top_x = bl - margin
        bot_x = br + margin
        if binary is not None:
            # Scan LEFT of bbox for a horizontal wire ending at the label.
            best_y_left = _find_continuous_dark_line(
                binary, axis='H',
                scan_lo=bt - margin, scan_hi=bb + margin + 1,
                span_lo=bl - 120, span_hi=bl - 5,
                min_run=40,
            )
            if best_y_left is not None:
                seed_y_left = best_y_left
            # Scan RIGHT of bbox for a horizontal wire starting at label.
            best_y_right = _find_continuous_dark_line(
                binary, axis='H',
                scan_lo=bt - margin, scan_hi=bb + margin + 1,
                span_lo=br + 5, span_hi=br + 120,
                min_run=40,
            )
            if best_y_right is not None:
                seed_y_right = best_y_right
        seeds = {
            'left':  (top_x, seed_y_left,  'left'),
            'right': (bot_x, seed_y_right, 'right'),
        }
    else:   # vertical
        top_x = cx
        bot_x = cx
        top_y = bt - margin
        bot_y = bb + margin
        if binary is not None:
            # Scan ABOVE the bbox for the top seed's wire column.
            # The wire behind the label itself is hidden by letter
            # strokes, so scanning inside the bbox finds no
            # continuous run. Look in a strip above the bbox where
            # the wire is clean.
            above_x = _find_continuous_dark_line(
                binary, axis='V',
                scan_lo=bl - margin, scan_hi=br + margin + 1,
                span_lo=bt - 120, span_hi=bt - 5,
                min_run=40,
            )
            if above_x is not None:
                top_x = above_x
                clean_top = _walk_to_clean_seed(binary, above_x,
                                                top_y, 'up')
                if clean_top is not None:
                    top_y = clean_top
            # Symmetric scan BELOW the bbox for the bottom seed.
            below_x = _find_continuous_dark_line(
                binary, axis='V',
                scan_lo=bl - margin, scan_hi=br + margin + 1,
                span_lo=bb + 5, span_hi=bb + 120,
                min_run=40,
            )
            if below_x is not None:
                bot_x = below_x
                clean_bot = _walk_to_clean_seed(binary, below_x,
                                                bot_y, 'down')
                if clean_bot is not None:
                    bot_y = clean_bot
        seeds = {
            'top':    (top_x, top_y, 'up'),
            'bottom': (bot_x, bot_y, 'down'),
        }
    return {
        'anchor':     (cx, cy),
        'label_text': anchor['text'],
        'orient':     anchor['orient'],
        'box':        (bl, bt, br, bb),
        'seeds':      seeds,
    }


_DIR_VEC = {'up': (0, -1), 'down': (0, 1), 'left': (-1, 0), 'right': (1, 0)}


def find_dot_near_label(binary, ch, anchor, search_radius=45, step=2):
    """
    Scan a ±search_radius window around the label center for the position
    with the highest dot_fill that also passes is_real_dot. This is the
    natural anchor for a 4-way terminal seed — wires radiate from the dot.

    Returns (x, y) of the dot center, or None if no real dot found.
    """
    cx, cy = anchor['cx'], anchor['cy']
    H, W = binary.shape
    best = None
    best_fill = DOT_FILL_THRESHOLD  # must beat threshold to qualify
    for dy in range(-search_radius, search_radius + 1, step):
        ny = cy + dy
        if not (0 <= ny < H):
            continue
        for dx in range(-search_radius, search_radius + 1, step):
            nx = cx + dx
            if not (0 <= nx < W):
                continue
            fill = ch.dot_fill(binary, nx, ny)
            if fill >= best_fill and ch.is_real_dot(binary, nx, ny):
                best_fill = fill
                best = (nx, ny)
    return best


_SNAP_MAX_CLUSTER_WIDTH = 14  # dashes on this dataset are up to ~13 px
                              # wide (short horizontal strokes on vertical
                              # ground wires). Horizontal caps at component
                              # junctions span the entire perp_scan window
                              # (31 px), so ≤14 catches real wires/dashes
                              # but rejects bars.


def _find_connected_cluster(row, center_idx):
    """
    Given a 1-D bool row and a center index, find the dark cluster that
    contains center_idx (or nearest connected cluster if center is dark).
    Returns (left_idx, right_idx) of the cluster, or None.
    """
    n = len(row)
    if not np.any(row):
        return None
    if 0 <= center_idx < n and row[center_idx]:
        left = center_idx
        while left > 0 and row[left - 1]:
            left -= 1
        right = center_idx
        while right < n - 1 and row[right + 1]:
            right += 1
        return (left, right)
    # Center is white — find nearest cluster by scanning outward
    for d in range(1, n):
        for idx in (center_idx - d, center_idx + d):
            if 0 <= idx < n and row[idx]:
                left = right = idx
                while left > 0 and row[left - 1]:
                    left -= 1
                while right < n - 1 and row[right + 1]:
                    right += 1
                return (left, right)
    return None


def snap_seed_to_wire(binary, sx, sy, direction, max_scan=25, perp_scan=22):
    """
    Starting from the naive seed (sx, sy), scan up to max_scan pixels in
    `direction` looking for the first row/column with a narrow dark
    cluster (≤ _SNAP_MAX_CLUSTER_WIDTH) on the expected wire line. If
    found, snap the seed onto that cluster's center so subsequent
    trace_slope starts squarely on the wire. Falls back to the input if
    no narrow wire is found.

    Wider clusters (horizontal caps, component bodies, busbars at
    junctions) are skipped so the snap lands on the thin wire we
    actually want to trace, not on a cap that happens to cross the seed
    line.

    The scan range is deliberately tight so we don't jump to a
    neighboring terminal's wire — bbox_margin=15 plus max_scan=25 means
    total reach ~40 px from the label center.
    """
    H, W = binary.shape
    dx, dy = _DIR_VEC[direction]
    for d in range(0, max_scan + 1):
        nx = sx + dx * d
        ny = sy + dy * d
        if not (0 <= nx < W and 0 <= ny < H):
            break
        if dy != 0:   # seed travels vertically → scan the horizontal row
            lo = max(0, nx - perp_scan)
            hi = min(W, nx + perp_scan + 1)
            row = (binary[ny, lo:hi] > 0)
            cluster = _find_connected_cluster(row, nx - lo)
            if cluster:
                cl, cr = cluster
                # Reject clusters that touch the window edge: they may
                # extend further out and be wider than they appear.
                touches_edge = (cl == 0) or (cr == len(row) - 1)
                width = cr - cl + 1
                if width <= _SNAP_MAX_CLUSTER_WIDTH and not touches_edge:
                    return (lo + (cl + cr) // 2, int(ny))
        else:          # horizontal travel → scan the vertical column
            lo = max(0, ny - perp_scan)
            hi = min(H, ny + perp_scan + 1)
            col = (binary[lo:hi, nx] > 0)
            cluster = _find_connected_cluster(col, ny - lo)
            if cluster:
                cl, cr = cluster
                touches_edge = (cl == 0) or (cr == len(col) - 1)
                width = cr - cl + 1
                if width <= _SNAP_MAX_CLUSTER_WIDTH and not touches_edge:
                    return (int(nx), lo + (cl + cr) // 2)
    return (sx, sy)


def resolve_terminal_template(template, anchor, binary=None, ch=None,
                              shared_row_ys=None):
    """
    Terminal seeds go in all 4 directions. Strategy in preference order:

      1. If `binary` and `ch` are provided and a real dot is found near
         the label, center the 4-way seeds on the DOT, each offset by
         DOT_RADIUS + 4 pixels outward. Wires radiate from terminal dots,
         so this is the natural anchor.
      2. Otherwise, if only `binary` is provided, use the bbox edge +
         bbox_margin as the seed position and snap each seed to the
         nearest narrow wire along its direction (snap_seed_to_wire).
      3. Otherwise (no binary), fall back to raw bbox-margin positions.

    If `shared_row_ys` is provided and this anchor's cy is in it, the
    anchor sits on a boundary/bus row shared with 3+ other terminals —
    only up/down seeds are emitted (left/right would ride the boundary).
    """
    cx, cy = anchor['cx'], anchor['cy']
    bl = anchor['x']
    bt = anchor['y']
    br = bl + anchor['width']
    bb = bt + anchor['height']
    margin = template['bbox_margin']
    dot_center = None

    if binary is not None and ch is not None:
        dot_center = find_dot_near_label(binary, ch, anchor)

    if dot_center is not None:
        dx_off = DOT_RADIUS + 4
        dot_x, dot_y = dot_center
        seeds = {
            'up':    (dot_x, dot_y - dx_off, 'up'),
            'down':  (dot_x, dot_y + dx_off, 'down'),
            'left':  (dot_x - dx_off, dot_y, 'left'),
            'right': (dot_x + dx_off, dot_y, 'right'),
        }
    else:
        raw_seeds = {
            'up':    (cx, bt - margin, 'up'),
            'down':  (cx, bb + margin, 'down'),
            'left':  (bl - margin, cy, 'left'),
            'right': (br + margin, cy, 'right'),
        }
        if binary is not None:
            # Wider perp_scan (45 vs default 22) — terminal labels are
            # often 20-40 px offset from their associated wire (the
            # OCR label sits next to the wire, not centered on it).
            # Sheet 11/19 X7 label cx=689 with wire at x=650 (37 px
            # offset) was missing entirely with the default snap.
            # Wider scan can reach a neighbouring terminal's wire,
            # but the connected-cluster + narrow-width check still
            # rejects non-narrow features (busbars, label glyphs).
            seeds = {
                name: (*snap_seed_to_wire(binary, sx, sy, sdir,
                                           perp_scan=45), sdir)
                for name, (sx, sy, sdir) in raw_seeds.items()
            }
        else:
            seeds = raw_seeds

    on_shared_row = bool(shared_row_ys and cy in shared_row_ys)
    # Aspect-ratio override: a bbox that is clearly tall is a
    # vertical-aligned label sitting on a vertical wire, even if OCR
    # mislabelled its orient or its cy doesn't land on a shared row.
    # Only fires when the label is definitely tall — ≥1.5x taller
    # than wide AND at least 40 px tall — so single-char square-ish
    # labels don't trigger it by accident.
    h_px = bb - bt
    w_px = br - bl
    tall_aspect = h_px >= 40 and h_px >= w_px * 1.5
    # Rule-N footprint: if the OCR token had a leading 'I' that was
    # stripped by Rule N, the 'I' was actually a thin vertical wire
    # stroke abutting the label. The label therefore sits ON a vertical
    # wire — only emit up/down seeds, never horizontal (which would
    # trace along nothing or worse, corner onto an unrelated bus).
    on_vert_wire = bool(anchor.get('on_vert_wire'))
    if on_shared_row or tall_aspect or on_vert_wire:
        seeds = {k: v for k, v in seeds.items() if k in ('up', 'down')}

    return {
        'anchor':     (cx, cy),
        'label_text': anchor['text'],
        'orient':     anchor['orient'],
        'box':        (bl, bt, br, bb),
        'seeds':      seeds,
        'dot_center': dot_center,          # None if no dot was found
        'on_shared_row': on_shared_row,    # True = suppressed horizontal seeds
        'on_vert_wire':  on_vert_wire,     # True = Rule-N corrected from leading-I
    }


def _terminal_seed_id(text):
    """Turn '13' → 'T_13', 'L2' → 'T_L2', '100' → 'T_100'."""
    safe = re.sub(r'[^A-Za-z0-9]', '_', text)
    return f'T_{safe}'


def _pe_seed_id(text):
    """Turn 'PE' → 'PE', 'PE-busbar' → 'PE_busbar'."""
    return re.sub(r'[^A-Za-z0-9]', '_', text)


def _ct_seed_id(text):
    """Turn '-CT1' → 'CT1'."""
    return re.sub(r'[^A-Za-z0-9]', '_', text).lstrip('_')


def _pe_wire_seed_id(text):
    """Turn '10HTR1PE' → 'PEW_10HTR1PE'; '-Q1:PE' → 'PEW_Q1_PE'."""
    safe = re.sub(r'[^A-Za-z0-9]', '_', text).strip('_')
    return f'PEW_{safe}'


def _find_horizontal_wire_run(binary, y, x_start, x_end, min_run):
    """First horizontal dark run ≥ min_run pixels within [x_start, x_end]
    at row y. Returns (run_start_x, run_end_x) or None."""
    H, W = binary.shape
    if not (0 <= y < H):
        return None
    x_start = max(0, x_start); x_end = min(W, x_end)
    if x_start >= x_end:
        return None
    row = binary[y, x_start:x_end] > 0
    in_run = False
    run_start = 0
    for i, v in enumerate(row):
        if v and not in_run:
            run_start = i
            in_run = True
        elif not v and in_run:
            if i - run_start >= min_run:
                return (x_start + run_start, x_start + i - 1)
            in_run = False
    if in_run and len(row) - run_start >= min_run:
        return (x_start + run_start, x_start + len(row) - 1)
    return None


def find_coil_wobble(binary, x_range, y_range,
                     min_height=25, min_wobble=3, min_variance=4,
                     col_step=2, perp_win=15):
    """
    Fallback coil detector — scan columns for a vertical feature with
    significant width variation (the coil wobble). Returns (x, y) of the
    strongest wobble signal or None. Used only when horizontal-wire
    detection fails.
    """
    x_lo, x_hi = x_range
    y_lo, y_hi = y_range
    H, W = binary.shape
    x_lo = max(0, x_lo); x_hi = min(W, x_hi)
    y_lo = max(0, y_lo); y_hi = min(H, y_hi)
    best = None
    best_score = 0
    for cx in range(x_lo, x_hi, col_step):
        widths = []
        for y in range(y_lo, y_hi):
            win_lo = max(0, cx - perp_win)
            win_hi = min(W, cx + perp_win + 1)
            row = binary[y, win_lo:win_hi] > 0
            idx = cx - win_lo
            if 0 <= idx < len(row) and row[idx]:
                left = idx
                while left > 0 and row[left - 1]:
                    left -= 1
                right = idx
                while right < len(row) - 1 and row[right + 1]:
                    right += 1
                widths.append(right - left + 1)
            else:
                widths.append(0)
        non_zero = [w for w in widths if w > 0]
        if len(non_zero) < min_height:
            continue
        variance = max(non_zero) - min(non_zero)
        if variance < min_variance:
            continue
        wobble_count = sum(1 for i in range(1, len(widths))
                           if widths[i] > 0 and widths[i-1] > 0
                           and abs(widths[i] - widths[i-1]) >= 2)
        if wobble_count < min_wobble:
            continue
        score = variance * 2 + wobble_count
        if score > best_score:
            best_score = score
            dark_ys = [y_lo + i for i, w in enumerate(widths) if w > 0]
            best = (cx, (min(dark_ys) + max(dark_ys)) // 2)
    return best


def resolve_ct_template(template, anchor, binary):
    """
    CT seeds go RIGHT on two horizontal secondary wires above and below
    the CT label. Primary detection: find the horizontal dark run at the
    expected y offset. Seed placed at the middle of the run.
    Returns a resolved template dict; seeds may be empty if detection fails.
    """
    cx, cy = anchor['cx'], anchor['cy']
    bl = anchor['x']
    bt = anchor['y']
    br = bl + anchor['width']
    bb = bt + anchor['height']
    x_start = cx + template['search_dx'][0]
    x_end   = cx + template['search_dx'][1]
    min_run = template['min_wire_length']
    tol = template['seed_y_tolerance']

    seeds = {}
    # Try each direction's expected y, with ±tol tolerance
    for name, dy_base, sdir in (
        ('up',   template['seed_dy_up'],   'right'),
        ('down', template['seed_dy_down'], 'right'),
    ):
        run = None
        for adj in range(-tol, tol + 1):
            y = cy + dy_base + adj
            run = _find_horizontal_wire_run(binary, y, x_start, x_end, min_run)
            if run:
                mid_x = (run[0] + run[1]) // 2
                seeds[name] = (mid_x, y, sdir)
                break

    return {
        'anchor':     (cx, cy),
        'label_text': anchor['text'],
        'orient':     anchor['orient'],
        'box':        (bl, bt, br, bb),
        'seeds':      seeds,
    }


def resolve_pe_busbar_template(template, anchor):
    """
    PE-busbar seeds anchor on a specific junction-dot position offset
    from the label center (derived from the user's annotation). From that
    dot, 4 seeds go out in each direction by seed_radius pixels.
    """
    cx, cy = anchor['cx'], anchor['cy']
    bl = anchor['x']
    bt = anchor['y']
    br = bl + anchor['width']
    bb = bt + anchor['height']
    dox, doy = template['dot_offset']
    dot_x, dot_y = cx + dox, cy + doy
    r = template['seed_radius']
    seeds = {
        'up':    (dot_x, dot_y - r, 'up'),
        'down':  (dot_x, dot_y + r, 'down'),
        'left':  (dot_x - r, dot_y, 'left'),
        'right': (dot_x + r, dot_y, 'right'),
    }
    return {
        'anchor':     (cx, cy),
        'label_text': anchor['text'],
        'orient':     anchor['orient'],
        'box':        (bl, bt, br, bb),
        'seeds':      seeds,
        'dot_center': (dot_x, dot_y),
    }


_PERPS = {'up': ('left', 'right'), 'down': ('left', 'right'),
          'left': ('up', 'down'), 'right': ('up', 'down')}


def _find_continuous_dark_line(binary, axis, scan_lo, scan_hi,
                               span_lo, span_hi, min_run=40):
    """
    Search for a continuous dark line parallel to `axis`.

    axis='V': scan each column in [scan_lo, scan_hi], find the column
      with the longest continuous run of dark pixels in the y range
      [span_lo, span_hi]. Returns the x of that column, or None.
    axis='H': symmetric — scan each row, look at x range.

    min_run: minimum continuous run required to accept the line.
    """
    H, W = binary.shape
    best_pos = None
    best_run = min_run - 1
    if axis == 'V':
        scan_lo = max(0, scan_lo); scan_hi = min(W, scan_hi)
        span_lo = max(0, span_lo); span_hi = min(H, span_hi)
        for x in range(scan_lo, scan_hi):
            col = binary[span_lo:span_hi, x] > 0
            run = 0
            longest = 0
            for v in col:
                if v:
                    run += 1
                    if run > longest:
                        longest = run
                else:
                    run = 0
            if longest > best_run:
                best_run = longest
                best_pos = x
    else:   # 'H'
        scan_lo = max(0, scan_lo); scan_hi = min(H, scan_hi)
        span_lo = max(0, span_lo); span_hi = min(W, span_hi)
        for y in range(scan_lo, scan_hi):
            row = binary[y, span_lo:span_hi] > 0
            run = 0
            longest = 0
            for v in row:
                if v:
                    run += 1
                    if run > longest:
                        longest = run
                else:
                    run = 0
            if longest > best_run:
                best_run = longest
                best_pos = y
    return best_pos


def _walk_to_clean_seed(binary, wire_x, start_y, direction,
                        clear_half_width=15, max_steps=250):
    """
    Walk along a vertical wire at column `wire_x` starting from `start_y`
    moving in `direction` ('up' or 'down'), until a y is found where the
    columns within [wire_x - clear_half_width, wire_x + clear_half_width]
    are empty *except* for a narrow wire stripe centered on wire_x.

    Returns the first clean y on the wire, or None if no clean spot is
    found within max_steps. Used by XREF seed placement to avoid landing
    inside an overlapping neighbor label bbox where letter strokes
    adjacent to the wire will confuse the tracer's width sensor.
    """
    H, W = binary.shape
    step = -1 if direction == 'up' else 1
    lo = max(0, wire_x - clear_half_width)
    hi = min(W, wire_x + clear_half_width + 1)
    # How thick a wire stripe to permit at wire_x: up to 5 px either side.
    wire_stripe_lo = max(0, wire_x - 5)
    wire_stripe_hi = min(W, wire_x + 6)
    y = start_y
    for _ in range(max_steps):
        if not (0 <= y < H):
            return None
        # wire must be dark at this y
        if not binary[y, wire_x] > 0:
            y += step
            continue
        row = binary[y, lo:hi] > 0
        # Darkness only in wire stripe — no adjacent label strokes
        darkness = row.nonzero()[0]
        if len(darkness):
            leftmost = lo + int(darkness.min())
            rightmost = lo + int(darkness.max())
            if (leftmost >= wire_stripe_lo and
                rightmost < wire_stripe_hi):
                return y
        y += step
    return None


def resolve_pe_wire_label_template(template, anchor, binary=None,
                                   shared_row_ys=None):
    """
    PE-suffix wire-label seeds. The label's own orientation dictates
    the wire's axis: a vertical label sits beside a vertical wire, a
    horizontal label sits above a horizontal wire. Place TWO seeds at
    a single point on the wire, one tracing each way along the wire's
    axis.

    Vertical label:
      Find the column inside/near the bbox with the longest continuous
      vertical dark run. Seeds at (that column, bbox.cy) direction
      up and down.

    Horizontal label:
      Symmetric — find the row with the longest horizontal run. Seeds
      at (bbox.cx, that row) direction left and right.

    If `binary` isn't provided or no line is found, falls back to a
    pair of seeds on the label's axis at the bbox center.

    Shared-row suppression: if the anchor is a horizontal-oriented
    label whose bbox overlaps a terminal-strip shared row, emit no
    seeds. These are almost always OCR concatenations like `1PE` → `IPE`
    where the real label is a plain `PE` terminal on the strip; seeding
    horizontally along the strip would ride the boundary across every
    terminal on it. The PE_TEMPLATE entry for the real PE terminal
    still fires on these rows and provides the correct up/down seeds.
    Vertical labels are unaffected.
    """
    cx, cy = anchor['cx'], anchor['cy']
    bl = anchor['x']
    bt = anchor['y']
    br = bl + anchor['width']
    bb = bt + anchor['height']
    w = anchor['width']
    h = anchor['height']
    # Trust the bbox shape over the OCR `orient` field: Google Vision
    # occasionally mislabels tall narrow labels like `-Q1:PE` as
    # horizontal. A bbox that's ≥1.3× taller than wide is vertical no
    # matter what the CSV says.
    is_vertical = (anchor['orient'] == 'vertical'
                   or (h >= 40 and h >= w * 1.5))
    margin = template['bbox_margin']

    # Rule: a horizontal-oriented PE-suffix label whose bbox overlaps a
    # terminal-strip shared row is almost certainly an OCR concatenation
    # (e.g. `1PE` read as `IPE`) sitting on the rail. Don't seed it —
    # the companion PE_TEMPLATE entry handles the real PE terminal.
    if (not is_vertical) and shared_row_ys:
        if any(bt <= sy <= bb for sy in shared_row_ys):
            return {
                'anchor':     (cx, cy),
                'label_text': anchor['text'],
                'orient':     anchor['orient'],
                'box':        (bl, bt, br, bb),
                'seeds':      {},
                'wire_pos':   None,
                'wire_axis':  None,
                'on_shared_row': True,
                'suppressed':    'horizontal_label_on_shared_row',
            }

    wire_pos = None
    wire_axis = None

    if binary is not None:
        if is_vertical:
            # Wire runs vertically. Look across the bbox width + margin on
            # each side for the column with the strongest vertical run.
            best_x = _find_continuous_dark_line(
                binary, axis='V',
                scan_lo=bl - margin, scan_hi=br + margin + 1,
                span_lo=bt - margin, span_hi=bb + margin + 1,
                min_run=40,
            )
            if best_x is not None:
                wire_pos = (best_x, cy)
                wire_axis = 'V'
        else:
            # Horizontal label. Wire runs horizontally.
            best_y = _find_continuous_dark_line(
                binary, axis='H',
                scan_lo=bt - margin, scan_hi=bb + margin + 1,
                span_lo=bl - margin, span_hi=br + margin + 1,
                min_run=40,
            )
            if best_y is not None:
                wire_pos = (cx, best_y)
                wire_axis = 'H'

    if wire_pos is None:
        # Fallback — seeds at bbox center on the label's axis
        wire_pos = (cx, cy)
        wire_axis = 'V' if is_vertical else 'H'

    wx, wy = wire_pos
    if wire_axis == 'V':
        seeds = {
            'up':   (wx, wy, 'up'),
            'down': (wx, wy, 'down'),
        }
    else:
        seeds = {
            'left':  (wx, wy, 'left'),
            'right': (wx, wy, 'right'),
        }
    return {
        'anchor':     (cx, cy),
        'label_text': anchor['text'],
        'orient':     anchor['orient'],
        'box':        (bl, bt, br, bb),
        'seeds':      seeds,
        'wire_pos':   wire_pos,
        'wire_axis':  wire_axis,
    }



def _xref_seed_id(text):
    """Turn '=61/33.3' → 'XR_61_33_3', '/102.3' → 'XR_same_102_3'."""
    # Strip leading = or /
    if text.startswith('='):
        body = text[1:]
        prefix = 'XR'
    elif text.startswith('/'):
        body = text[1:]
        prefix = 'XR_same'
    else:
        body = text
        prefix = 'XR'
    # Replace non-alnum with underscore
    safe = re.sub(r'[^A-Za-z0-9]', '_', body)
    return f'{prefix}_{safe}'


def get_all_seeds(text_anchors, binary=None):
    """
    Resolve every known template against the OCR anchors and return a flat
    dict {seed_name: (x, y, direction)}.

    Naming:
      CB seeds keep the original L1_top/L1_bot/... names.
      PB seeds get prefixed by the PB id, e.g. PB1_top, PB1_right, PB1_bottom.
    """
    seeds = {}

    # CB template — single instance per sheet
    for cb in find_anchors(text_anchors, CB_TEMPLATE['label_text']):
        tpl = resolve_template(CB_TEMPLATE, cb)
        for name, seed in tpl['seeds'].items():
            seeds[name] = seed

    # PB template — multiple instances possible (PB1, PB2, ...)
    for pb in find_anchors_by_prefix(text_anchors, PB_TEMPLATE['label_prefix']):
        pb_id = pb['text'].lstrip('-')   # 'PB1'
        tpl = resolve_template(PB_TEMPLATE, pb)
        for name, seed in tpl['seeds'].items():
            seeds[f'{pb_id}_{name}'] = seed

    # Cross-reference labels — many per sheet, duplicates allowed
    # (e.g. two /102.3 labels on different wires).
    xref_counts = {}
    for xr in find_anchors_by_regex(text_anchors, XREF_TEMPLATE['label_regex']):
        base_id = _xref_seed_id(xr['text'])      # 'XR_61_33_3'
        xref_counts[base_id] = xref_counts.get(base_id, 0) + 1
        instance_id = (base_id if xref_counts[base_id] == 1
                       else f'{base_id}__{xref_counts[base_id]}')
        tpl = resolve_xref_template(XREF_TEMPLATE, xr, binary=binary)
        for name, seed in tpl['seeds'].items():
            seeds[f'{instance_id}_{name}'] = seed

    shared_row_ys = find_shared_row_ys(
        _collect_terminal_like_anchors(text_anchors))

    # Terminal labels — small numeric or letter+digit tags.
    term_counts = {}
    for tm in find_anchors_by_any_regex(
            text_anchors, TERMINAL_TEMPLATE['label_regexes']):
        base_id = _terminal_seed_id(tm['text'])
        term_counts[base_id] = term_counts.get(base_id, 0) + 1
        instance_id = (base_id if term_counts[base_id] == 1
                       else f'{base_id}__{term_counts[base_id]}')
        tpl = resolve_terminal_template(
            TERMINAL_TEMPLATE, tm, shared_row_ys=shared_row_ys)
        for name, seed in tpl['seeds'].items():
            seeds[f'{instance_id}_{name}'] = seed

    # PE (plain) labels. Reuses the 4-directional bbox-relative seed
    # layout from the terminal template.
    pe_counts = {}
    for pe in find_anchors_by_regex(text_anchors, PE_TEMPLATE['label_regex']):
        base_id = _pe_seed_id(pe['text'])
        pe_counts[base_id] = pe_counts.get(base_id, 0) + 1
        instance_id = (base_id if pe_counts[base_id] == 1
                       else f'{base_id}__{pe_counts[base_id]}')
        tpl = resolve_terminal_template(
            PE_TEMPLATE, pe, shared_row_ys=shared_row_ys)
        for name, seed in tpl['seeds'].items():
            seeds[f'{instance_id}_{name}'] = seed

    # PE-busbar labels — dot-offset anchored, 4-way.
    pb_counts = {}
    for pb in find_anchors_by_regex(text_anchors, PE_BUSBAR_TEMPLATE['label_regex']):
        base_id = _pe_seed_id(pb['text'])
        pb_counts[base_id] = pb_counts.get(base_id, 0) + 1
        instance_id = (base_id if pb_counts[base_id] == 1
                       else f'{base_id}__{pb_counts[base_id]}')
        tpl = resolve_pe_busbar_template(PE_BUSBAR_TEMPLATE, pb)
        for name, seed in tpl['seeds'].items():
            seeds[f'{instance_id}_{name}'] = seed

    # CT (current transformer) secondary wires.
    if binary is not None:
        ct_counts = {}
        for ct in find_anchors_by_regex(text_anchors, CT_TEMPLATE['label_regex']):
            base_id = _ct_seed_id(ct['text'])
            ct_counts[base_id] = ct_counts.get(base_id, 0) + 1
            instance_id = (base_id if ct_counts[base_id] == 1
                           else f'{base_id}__{ct_counts[base_id]}')
            tpl = resolve_ct_template(CT_TEMPLATE, ct, binary)
            for name, seed in tpl['seeds'].items():
                seeds[f'{instance_id}_{name}'] = seed

    # PE-suffix wire labels (e.g. 10HTR1PE, -Q1:PE). 2 seeds each, one
    # in each direction along the detected wire's axis.
    pew_counts = {}
    for pe_w in find_anchors_by_regex(
            text_anchors, PE_WIRE_LABEL_TEMPLATE['label_regex']):
        base_id = _pe_wire_seed_id(pe_w['text'])
        pew_counts[base_id] = pew_counts.get(base_id, 0) + 1
        instance_id = (base_id if pew_counts[base_id] == 1
                       else f'{base_id}__{pew_counts[base_id]}')
        tpl = resolve_pe_wire_label_template(
            PE_WIRE_LABEL_TEMPLATE, pe_w, binary=binary)
        for name, seed in tpl['seeds'].items():
            seeds[f'{instance_id}_{name}'] = seed

    return seeds


def get_all_resolved_templates(text_anchors, binary=None, ch=None):
    """
    Like get_all_seeds but returns the FULL resolved template per instance,
    including the box. Useful for template visualization.

    If `binary` and `ch` are provided, terminal-style (TERM, PE) seeds
    use dot-anchored placement; if only `binary`, they use wire-snap.

    Returns list of (kind, resolved_template) tuples.
    """
    shared_row_ys = find_shared_row_ys(
        _collect_terminal_like_anchors(text_anchors))
    out = []
    for cb in find_anchors(text_anchors, CB_TEMPLATE['label_text']):
        out.append(('CB', resolve_template(CB_TEMPLATE, cb)))
    for pb in find_anchors_by_prefix(text_anchors, PB_TEMPLATE['label_prefix']):
        out.append(('PB', resolve_template(PB_TEMPLATE, pb)))
    for xr in find_anchors_by_regex(text_anchors, XREF_TEMPLATE['label_regex']):
        out.append(('XREF', resolve_xref_template(XREF_TEMPLATE, xr, binary=binary)))
    for tm in find_anchors_by_any_regex(
            text_anchors, TERMINAL_TEMPLATE['label_regexes']):
        out.append(('TERM', resolve_terminal_template(
            TERMINAL_TEMPLATE, tm, binary=binary, ch=ch,
            shared_row_ys=shared_row_ys)))
    for pe in find_anchors_by_regex(text_anchors, PE_TEMPLATE['label_regex']):
        out.append(('PE', resolve_terminal_template(
            PE_TEMPLATE, pe, binary=binary, ch=ch,
            shared_row_ys=shared_row_ys)))
    for pb in find_anchors_by_regex(text_anchors, PE_BUSBAR_TEMPLATE['label_regex']):
        out.append(('PE_BUSBAR', resolve_pe_busbar_template(PE_BUSBAR_TEMPLATE, pb)))
    for pew in find_anchors_by_regex(
            text_anchors, PE_WIRE_LABEL_TEMPLATE['label_regex']):
        out.append(('PE_WIRE_LABEL', resolve_pe_wire_label_template(
            PE_WIRE_LABEL_TEMPLATE, pew, binary=binary,
            shared_row_ys=shared_row_ys)))
    if binary is not None:
        for ct in find_anchors_by_regex(text_anchors, CT_TEMPLATE['label_regex']):
            out.append(('CT', resolve_ct_template(CT_TEMPLATE, ct, binary)))
    return out
