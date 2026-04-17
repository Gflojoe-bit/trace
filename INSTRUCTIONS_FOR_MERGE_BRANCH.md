# Instructions for the text-merge branch

**Context:** The new pipeline on your merge branch emits
`10_sheet_101_annotated.png` and `10_sheet_101_paragraphs.csv`. The wire
tracer on the `quizzical-jang` branch needs a **clean (non-annotated)
version of the same cropped image** to trace on.

Same DPI as before (500). The output is just cropped — ~335px off the left
and ~415px off the top, compared to the old image in `extraction_results/`.

The CSV's merger is working correctly:
- Cross-refs like `=61/33.3`, `=61/32.3`, `=41/109.3`, `-FDS1+GDW`,
  `-SG1+MHI` now arrive as single rows.
- Row count dropped from 312 → 170 on sheet 101.
- `-CB1` and `-PB1` are clean single tokens (center coords shifted by the
  crop delta).

---

## What to add

**File:** `trace/pipeline.py`
**Location:** around line 310, inside the `if annotate_output:` block (or
a new sibling block if you want clean-saving to be unconditional).

Current code that saves the annotated PNG:

```python
            # Annotate if requested
            if annotate_output:
                ann_file = (Path(output_dir)
                            / f"{pdf_stem}_sheet_{sheet}_annotated.png")
                annotate(schematic_img, filtered, str(ann_file))
                print(f"done → {count} words, "
                      f"{len(filtered)} filtered paragraphs, annotated")
```

**Add a clean save, always** (not gated by `--annotate`), so the wire
tracer can run even when the user hasn't asked for annotation:

```python
            # Save the clean cropped sheet image alongside the CSV so
            # downstream tracers can work on the same coordinate system
            # that the paragraphs CSV was generated from.
            clean_file = (Path(output_dir)
                          / f"{pdf_stem}_sheet_{sheet}.png")
            cv2.imwrite(str(clean_file), schematic_img)

            # Annotate if requested
            if annotate_output:
                ...
```

Make sure `import cv2` is at the top of the file (it probably already is).

---

## File naming

Use `{pdf_stem}_sheet_{sheet}.png` — no suffix. That mirrors the existing
convention (`..._annotated.png`, `..._paragraphs.csv`) and is what the
tracer side expects to find.

Full names for sheet 101 of 10.pdf:

```
pipeline_500dpi/10_sheet_101.png             ← new clean image
pipeline_500dpi/10_sheet_101_paragraphs.csv  ← already there
pipeline_500dpi/10_sheet_101_annotated.png   ← already there
```

---

## Test after adding

Run the same command you used before:

```
python pipeline.py schematics/electrical/10.pdf --schematic --dpi 500 \
  --filter --annotate --output pipeline_500dpi --knowledge trace_knowledge.json
```

Then verify:

```bash
ls pipeline_500dpi/10_sheet_101.png
python3 -c "import cv2; img = cv2.imread('pipeline_500dpi/10_sheet_101.png'); print(img.shape)"
```

Expected shape: `(3342, 5183, 3)` — same as the annotated PNG but with no
colored boxes drawn on top.

You can also visually confirm it looks like a plain schematic without any
annotation rectangles.

---

## What happens on the tracer side after this

On `quizzical-jang` I'll do a small follow-up:

1. Update `templates.py::load_text_anchors()` to read the new CSV's
   `text_nospace` column (new CSV uses `text_nospace` / `text_joined`
   instead of `text`).
2. Point the tracer's default `--image` at
   `pipeline_500dpi/10_sheet_101.png`.
3. Run `trace_all_templates.py` — the existing offsets are invariant
   under the translation, so the traces should be identical to what we
   have now (blades fire at the same relative positions).

No template offset changes needed. The OCR-anchored design handles the
crop automatically.

---

## Why this helps

Right now the wire tracer is stuck on the old image + old un-merged CSV.
Once the clean cropped image exists, the tracer can run on the new
coordinate system and start benefiting from the merger's cleaned-up
cross-references — which is exactly what we need before we can use those
cross-refs as anchors for multi-sheet tracing.
