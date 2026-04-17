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

# =============================================================================
# Templates
# =============================================================================
#
# Box format: (dx_left, dy_top, dx_right, dy_bot)  — relative to label CENTER
# Seeds: dict of seed_name → (dx, dy, direction)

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

PB_TEMPLATE = {
    'label_prefix': '-PB',   # matches -PB1, -PB2, ...
    'box': (86, 8, 334, 127),
    'seeds': {
        'top':    (201,  12, 'up'),     # vertical wire above PB body
        'right':  (329,  97, 'right'),  # horizontal ground branch (dashed)
        'bottom': (200, 121, 'down'),   # vertical wire below PB body
    },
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
        for row in reader:
            if use_nospace:
                text = row['text_nospace'].strip()
                if text.startswith('*'):
                    text = text[1:]
            else:
                text = row['text'].strip()
            anchors.append({
                'sheet': row['sheet'],
                'text':  text,
                'cx':    int(row['center_x']),
                'cy':    int(row['center_y']),
            })
    return anchors


def find_anchors(anchors, label_text):
    """All anchors with exact text match."""
    return [a for a in anchors if a['text'] == label_text]


def find_anchors_by_prefix(anchors, prefix, max_len=6):
    """All anchors whose text starts with prefix and is short (label-like)."""
    return [a for a in anchors
            if a['text'].startswith(prefix) and len(a['text']) <= max_len]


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


def get_all_seeds(text_anchors):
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

    return seeds


def get_all_resolved_templates(text_anchors):
    """
    Like get_all_seeds but returns the FULL resolved template per instance,
    including the box. Useful for template visualization.

    Returns list of (kind, resolved_template) tuples.
    """
    out = []
    for cb in find_anchors(text_anchors, CB_TEMPLATE['label_text']):
        out.append(('CB', resolve_template(CB_TEMPLATE, cb)))
    for pb in find_anchors_by_prefix(text_anchors, PB_TEMPLATE['label_prefix']):
        out.append(('PB', resolve_template(PB_TEMPLATE, pb)))
    return out
