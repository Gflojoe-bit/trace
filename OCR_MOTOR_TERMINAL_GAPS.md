# OCR — Missing Motor Terminal Labels (Investigation Note)

**Branch:** `claude/friendly-mendel`
**HEAD at write-time:** `1d4c83b`
**Forwarded from:** line-tracer chat (`claude/trace-fixes` / `claude/quizzical-jang`)
**Date:** 2026-04-29

---

## TL;DR

Sheet 102 has **at least 4 motor-terminal labels** that are visually
present on the schematic but **missing entirely** from Google Vision's
OCR output:

| Label | Approx. center | Sibling already detected |
|-------|----------------|--------------------------|
| `1U`  | (1670, 264)    | `1W` at (2131, 277)      |
| `1V`  | (1897, 264)    | `1W` at (2131, 277)      |
| `4V`  | (2940, 924)    | `4U` at (2689, 912)      |
| `4W`  | (3170, 924)    | `4U` at (2689, 912)      |

These are ordinary `^[1-9][UVW]$` motor winding pins. The line tracer
detected junction dots on the horizontal bus at each of those positions
(y=291 and y=948), confirming there really is a labeled terminal there.

This is **not a paragraph-filter bug** — Rules A/B/C/F/G/H/J/K/L all
work correctly on what they receive. The data just isn't in the JSON.

---

## Why this matters downstream

From the line-tracer chat:

> Once `1W` has 2 siblings at y=291, shared-row triggers (≥3 motors
> with our regex), horizontal seeds get blocked. Same root cause as
> the missing 4V/4W. This fixes both problems in one shot.
>
> 1U/1V/1W → 3 anchors at y≈264 → shared-row triggers → horizontal
>   seeds blocked → no more sweep through -TR1
>
> 4U/4V/4W → already 4 motors at y≈920 share row, so just adds
>   dots-with-seeds, no behavior change for shared-row

So with all 6 labels present, the tracer's "shared-row triggers
horizontal-block" logic activates and stops the bad horizontal sweep
through `-TR1` we observed earlier (the `2u` and `2w` corner-and-go-
horizontal traces along the transformer rectangle border).

**Fixing the OCR gap fixes the tracer behavior** — no tracer changes
needed.

---

## What the missing labels look like (vs detected siblings)

Detected on sheet 102:

```
'1W' words=['1W']  @ (2135, 252) w=35 h=24 horizontal
'2u'  (was 'Zu', Rule C corrected)  @ (328, 909) w=37 h=26
'2v' words=['2v']  @ (558, 908) w=35 h=25
'2W'  (was 'ZW', Rule C corrected)  @ (787, 908) w=41 h=26
'4U' words=['4U']  @ (2689, 912) w=42 h=24
```

Spacing pattern: motor terminals come in U/V/W triplets, ~230 px apart
on this sheet at 500 DPI.

Predicted missing positions (from the spacing pattern):

```
1U  approx center_x ≈ 1688  (2148 - 460)   user reports ~(1670, 264)
1V  approx center_x ≈ 1918  (2148 - 230)   user reports ~(1897, 264)
4V  approx center_x ≈ 2940  (2710 + 230)   user reports ~(2940, 924)
4W  approx center_x ≈ 3170  (2710 + 460)   user reports ~(3170, 924)
```

Predictions match line-tracer-reported positions to within ~20 px,
confirming the row-completion approach is sound.

---

## Why is Google Vision missing them?

Three working hypotheses, in decreasing likelihood:

1. **Confidence threshold dropping these glyphs.** The detected siblings
   (`1W`, `2u`, `2v`, `2W`, `4U`) have similar typography. Whatever
   Google Vision returned might pass with low confidence; the missing
   ones might fall below an internal threshold.

2. **Glyph occlusion by drawing primitives.** Each terminal label sits
   directly above a horizontal bus line and a junction dot. Some of
   them might be touching/overlapping the drawing geometry just enough
   to be filtered out as "non-text" by Google's text-vs-graphics
   classifier.

3. **OCR pass batching effect.** Google sends a single image and
   returns all detections. Sometimes a glyph in a busy region gets
   silently dropped. Re-cropping just that region and re-OCRing often
   recovers it.

Without API confidence scores per detection (we don't request or save
them), we can't rule out hypothesis 1 directly.

---

## Possible fixes — pick one

### Option A: Row-completion synthesis (recommended)

When we detect 1+ motor terminals in a row (matching `^[1-9][UVW]$` or
the lowercase variant), and we know motors come in U/V/W triplets:

1. Find all detected motor terminals on the sheet.
2. Group them by `y` (within ±10 px) — that's a "row".
3. For each row that has 1 or 2 of the U/V/W triplet detected:
   - Use the detected member's x position and the known ~230 px spacing
     to predict the missing positions.
   - Synthesize a paragraph at each predicted (x, y) with the right
     text (`1U`, `1V`, etc.) and a small bbox sized to match siblings.
   - Mark them with `synthesized: true` in the JSON for audit.
4. Insert synthesized paragraphs into the filtered output.

**Pros:**
- Zero additional API cost (no re-OCR).
- Deterministic — no false positives if guards are tight.
- Same approach can fix the L1/L/l/Kk gaps on sheet 101.

**Cons:**
- The 230 px spacing is page-specific (depends on schematic layout).
  Need to derive it per-row from detected siblings rather than hardcode.
- If a row only has ONE detection, we don't know if the missing two
  are to the left, right, or split. A 3-sibling row gives us
  unambiguous spacing.

### Option B: Re-OCR focused crops

For each sheet, after the first pass, crop the y-bands where we
detected partial motor rows and re-OCR with `DOCUMENT_TEXT_DETECTION`
again. Insert any new detections into the JSON.

**Pros:**
- Lets Google find the labels rather than synthesizing them.
- Works on any kind of missed label, not just motor terminals.

**Cons:**
- Costs ~1 extra API call per sheet that has a partial row.
- Still risks Google missing them again (same input → same output).

### Option C: Template-match from a known landmark

If a `1W` is detected, slide a `1U`/`1V` template across the predicted
x positions and emit a synthetic detection if the pixel pattern matches
above some threshold.

**Pros:**
- More robust than blind synthesis — actually verifies the label is
  there.

**Cons:**
- Per-character templates needed (digit + letter).
- Complex; bigger code surface.
- The dots in the line-tracer report already give us position
  certainty — template matching is overkill.

---

## My recommendation

**Option A** with derived spacing per row.  Implementation sketch:

```python
def synthesize_motor_row(filtered: List[Dict]) -> List[Dict]:
    """Look for partial motor-terminal rows and synthesize missing
    siblings using the detected-sibling spacing."""
    # Find all motor-terminal paragraphs
    motor_re = re.compile(r"^[1-9][UVWuvw]$")
    motors = [p for p in filtered
              if motor_re.match(p.get("text_normalized") or "")]

    # Group by y (±10 px tolerance)
    rows = group_by_y(motors, tolerance=10)

    out = list(filtered)
    for row in rows:
        if len(row) < 2:
            continue   # need at least 2 siblings to derive spacing
        # ... derive spacing, predict missing positions, append
    return out
```

Run as a post-filter pass.  Synthesized paragraphs get
`synthesized: true` so downstream can flag them.

**If we go with Option A, do it AFTER the merge to `pipeline-generalize`**
— it's a behavior change, not just a fix. The line tracer can adapt
to either having or not having the synthesized labels (its shared-row
trigger logic doesn't care whether they came from OCR or synthesis).

---

## Cross-reference

- Earlier visual confirmation that `4V`/`4W` are present on sheet 102
  but missing from OCR — see [INSTRUCTIONS_FOR_WIRE_TRACER.md](INSTRUCTIONS_FOR_WIRE_TRACER.md)
  "Known OCR gaps" section.
- Sheet 101 has the same class of problem with `L1` (bus-bar phase
  label), `L`/`l` (CT secondaries x6), and `Kk` (CT primaries glued
  by Google).
- Same row-completion technique would fix the sheet 101 cases too.
