# Text Merge Audit — OCR Cross-Reference Reliability

**Date:** 2026-04-15
**Status:** Diagnosis only. Fix not yet applied.
**Trustworthiness rating:** 3/10 — anchor data is dirty at source.

## TL;DR

A proper text merger exists at [`trace/text_merge.py`](trace/text_merge.py)
but it is **never called** in the extraction pipeline. The CSV files we
anchor on (e.g. `extraction_results/10_sheet_101_text_500dpi.csv`) are raw
Google Vision OCR output. They contain **539 rows when they should contain
~465** after merging.

Simple labels like `-CB1`, `-W2061`, `-PB1`, `-FDS1` happen to come through
the OCR as single tokens, so the wire tracing CB and PB templates we built
in this session **work on already-clean anchors**. We got lucky.

The split ones are the **multi-segment cross-references** like `=61/33.3`,
which appear as four separate rows in the CSV. Anything we try to anchor on
those will fail.

## Where the merger lives (and why it's bypassed)

- **Merger module:** `trace/text_merge.py` (lines 1–501)
- **Merge function:** `merge_detections()`
- **Merge rule:**
  - **Stage 1 (vertical):** RMS center-X grouping for rotated text;
    tolerances `v_x_tolerance=4px`, `v_y_gap_max=10px`. Stops merging at
    letter prefixes or `digit.digit` patterns. (lines 202–229)
  - **Stage 2 (horizontal):** Same row, gap `< 4px`, matching font height.
    Fragment chars (`=`, `/`, `+`, `-`) trigger merges. (lines 416–431,
    `_merge_row()` at 468)
- **Quality:** Logic is sound — handles vertical rotated text, fragment
  detection, digit.digit stops. The problem is purely that nothing calls it.

- **Pipeline that should call it:** `trace/pipeline.py` (lines 152–245).
  It calls `extract_schematic_text()` and `validate_schematic_text()`
  but **never `merge_detections()`**. The CSV is exported from raw
  detections.

## Concrete evidence in the CSV

CSV: `extraction_results/10_sheet_101_text_500dpi.csv`
Columns: `section, sheet, page, text, x, y, width, height, center_x, center_y`

### Horizontal split — `=61/33.3` exists as 4 separate rows

```
=10,101,1,=,    3895,1148,16,33,3903,1164
=10,101,1,61,   3917,1148,38,33,3936,1164
=10,101,1,/,    3959,1148,21,33,3969,1164
=10,101,1,33.3, 3986,1148,79,33,4025,1164
```

Same `y=1148`, gaps of 6px between tokens. Should merge horizontally to a
single row reading `=61/33.3`.

### Vertical split — column at `x≈5109`

```
=10,101,1,71,    5109,3476,36,36,5125,3494
=10,101,1,/,     5109,3449,32,21,5125,3459
=10,101,1,106.2, 5109,3349,32,96,5125,3397
```

Stacked vertically (rotated text), some y-gaps even overlapping. Should
merge to `=71/106.2`.

### Orphan fragment counts

| char | count alone in CSV |
|------|--------------------|
| `+`  | 23                 |
| `-`  | 22                 |
| `=`  | 15                 |
| `/`  | 14                 |

**Total: 74 orphaned single-character fragments** that should have been
merged into adjacent tokens.

### What survived intact

- `-W1902`, `-W1944`, `-W2061`, `-W2702`
- `-FDS1`, `-CT1`, `-CB1`, `-PB1`
- `-HTR1`, `-PM1`, `-SG1`

These are simple component labels that Google Vision returns as one box.
Our `templates.py` lookups (`find_anchors(anchors, '-CB1')` etc.) work
because of this.

## Issues, ordered by impact

1. **CRITICAL — merger never invoked.** Pipeline writes raw OCR straight
   to CSV. Every cross-reference that splits during OCR stays split.

2. **Vertical merges blocked.** Rotated cross-refs (e.g. column at
   `x≈5109`) remain as 3 stacked rows even though tokens overlap or have
   sub-10px gaps. RMS column detection in `text_merge.py:99–129` would
   handle this if invoked.

3. **Horizontal merges blocked.** Tight horizontal sequences like
   `= 61 / 33.3` (gaps of 6px) sit unmerged. `_merge_row()` in
   `text_merge.py:468` handles this if invoked.

4. **Fragment loss risk.** 74 isolated `=` `/` `+` `-` rows. Any downstream
   filter that drops "too short" tokens silently loses them.

5. **No merge validation in pipeline.** `trace/extraction_schema.py:57`
   stores raw detections. No post-OCR cleanup before CSV export.

## Proposed fix (for the next chat)

1. In `trace/pipeline.py` around line 208 (after `validate_schematic_text()`
   and before CSV export), call `merge_detections()` from
   `trace/text_merge.py`.
2. Re-run the pipeline on sheet 101 → regenerate
   `extraction_results/10_sheet_101_text_500dpi.csv`.
3. Verify:
   - Row count drops from 539 → ~465
   - Search for `=61/33.3`, `=71/106.2`, `=61/32.3` as **single rows**
   - Re-run `templates.py`'s `get_all_seeds()` and confirm
     `-CB1`, `-PB*` anchors still resolve to the same coordinates as before
   - Run `trace_all_templates.py` end-to-end — should be unchanged for
     CB/PB seeds since those anchors weren't broken

## Files to know (for the next chat)

- `trace/text_merge.py` — merger (already written, never called)
- `trace/pipeline.py` — extraction pipeline, line ~208 is the insertion
  point
- `trace/google_ocr.py` — raw Google Vision wrapper
- `trace/extraction_schema.py:57` — schema for raw detections
- `extraction_results/10_sheet_101_text_500dpi.csv` — current dirty CSV
- `templates.py` — current consumer of the CSV (worth re-validating after
  the fix)

## Branch handoff

Wire-tracer + templates work is on branch `claude/quizzical-jang` and is
committed cleanly. The text merge fix should be done in a **separate
worktree** off `main` to keep concerns separated.
