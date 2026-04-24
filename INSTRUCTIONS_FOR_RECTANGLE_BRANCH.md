# Instructions for the rectangle-detection branch

**Context:** Wire tracing is done. `trace_all_templates.py` on sheet 101
produces ~150 seeds across 7 template kinds (CB, PB, XREF, TERM, PE,
PE_BUSBAR, CT) and traces meaningful wire paths through each. Rectangle
detection is the next layer — finding component body outlines (CB
cabinet, MPM1 box, HTR1 housing, MV switch cell, etc.) on top of the
traced wires.

---

## What you have to build ON

Everything in `trace/` is stable and committed. You'll call into it.

### `trace/trace_all_templates.py`

Runs every template's seeds on a sheet and returns a list of trace
results per kind. Each result is a dict:

```python
{
    'label':    'L1_top',                 # seed id
    'seed':     (2392, 441),              # start (x, y)
    'dir':      'up',
    'paths':    [[(2392,441), (2392,440), ...], ...],  # list of segments
    'events':   [{'type': 'corner', 'x': ..., 'y': ...}, ...],
    'branches': [{'x': ..., 'y': ..., 'dir': ..., 'label': ...}, ...],
}
```

`paths` is a list of polyline segments (each segment a list of (x, y)
tuples). Every traced pixel a template walked through is in this list.

### `trace/templates.py`

Defines CB, PB, XREF, TERMINAL, PE, PE_BUSBAR, CT templates and the
resolvers that produce seed positions from OCR text anchors. Exports:

- `load_text_anchors(csv_path)` — read the paragraphs CSV
- `get_all_seeds(anchors, binary=None)` — flat `{seed_name: (x,y,dir)}`
- `get_all_resolved_templates(anchors, binary=None, ch=None)` — list of
  `(kind, resolved_dict)` tuples. Each resolved dict has `anchor`,
  `label_text`, `box` (the label's own bbox or the template-region box),
  `seeds`, `dot_center` (if found), `on_shared_row` (if suppressed).

### `trace/trace_from_seed.py`

Underlying tracer. Probably don't need to touch; just call `trace_slope`
directly if you need custom traces.

---

## Inputs for rectangle detection

Per sheet (currently set up for sheet 101):

```
pipeline_500dpi/10_sheet_101.png              ← clean cropped PNG, 5183×3342
pipeline_500dpi/10_sheet_101_paragraphs.csv   ← text anchors from the OCR merger
pipeline_500dpi/all_templates_trace.png       ← visualization of every trace
```

---

## Suggested pipeline

1. **Load the binary schematic** — same as we do in the tracer:
   `cv2.threshold(gray, 140, 255, cv2.THRESH_BINARY_INV)`.

2. **Mask out text** — use the OCR CSV bounding boxes. For every row, fill
   the bbox with white. Text characters confuse contour-based rectangle
   detection.

3. **Mask out traced wires** — iterate every segment of every trace from
   `trace_all_templates.py`, paint the path as white-pixel strokes on the
   binary. Now most of the "thin line" content is gone.

4. **What's left should be mostly rectangle outlines** — the housings,
   cabinets, component bodies. Also some symbol innards (coils, switches,
   fuses) and the dashed boundary/ground lines that aren't masked
   because we don't trace every ground.

5. **Rectangle extraction** — OpenCV has `cv2.findContours` on the
   residual, then filter contours by:
   - Area (ignore tiny ones)
   - Rectangularity (contour area / bounding-rect area >= ~0.85 for true
     rectangles; lower for symbol bodies that are roughly rectangular)
   - Aspect ratio (discard long-thin leftover wire segments)
   - Minimum size (discard noise)

6. **Anchor each rectangle to the nearest template label** — each
   component has an OCR label (`-CB1`, `-MPM1`, `-HTR1`, etc.). For each
   detected rectangle, find the label whose center is closest (or inside
   the rect). That's the rectangle's component ID.

---

## Reference: old rectangle scripts (stale)

These exist at the root but are from before the current tracer + text
merger. DO NOT wire them into the new code — port logic if useful.

- `detect_rectangles.py` (520 lines) — older pipeline that rolls its
  own CB wire detection and rectangle extraction. The CB-detection half
  is now handled by our templates.
- `detect_component_boxes.py` (931 lines) — bigger-scope component body
  detection. Worth reading for ideas on filtering / clustering.
- `mask_component_boxes.py` — masking helper.
- `extract_symbol_components.py` — symbol-level decomposition.
- `detect_cb_symbol.py`, `detect_schematic_lines.py` — smaller attempts.
- `debug_incomplete_box.py` — debugging for partial rectangles.

In the main repo root there's also a different `detect_rectangles.py`
and a `find_rectangles_simple.py`. Same guidance: reference only.

---

## What "done" looks like

Per-sheet JSON output alongside the other sheet files:

```
pipeline_500dpi/10_sheet_101_rectangles.json
```

Shape suggestion:

```json
{
  "sheet": "101",
  "rectangles": [
    {
      "id": "R1",
      "bbox": [x0, y0, x1, y1],
      "polygon": [[x,y], ...],              // optional precise contour
      "area": 12345,
      "aspect_ratio": 1.43,
      "anchor_label": "-CB1",               // nearest OCR label, if any
      "anchor_distance": 42                 // px from rect center to label
    },
    ...
  ]
}
```

Plus an annotated PNG `10_sheet_101_rectangles.png` for visual audit.

---

## Branch suggestion

Start a new worktree off `main`:

```
git worktree add .claude/worktrees/rectangles main
cd .claude/worktrees/rectangles
# make changes on a new branch claude/rectangles
```

Keeps tracer work and rectangle work reviewable separately.

---

## Current tracer branch state

On `claude/quizzical-jang`, last commit `HEAD`. 11 templates-related
commits, 8 surface scripts archived, production code lives in `trace/`
with a clean self-contained module. All 6 CB + 1 PB + 18 XREF + 20 TERM
+ 7 PE + 2 PE-busbar + 3 CT = 49 template instances resolve correctly.

Branch is not pushed; stays local per current policy.
