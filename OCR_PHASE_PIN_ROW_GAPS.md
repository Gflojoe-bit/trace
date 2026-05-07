# OCR — Missing Phase-Pin Labels (Investigation Note)

**Branch:** `claude/friendly-mendel`
**Forwarded from:** line-tracer chat (`claude/trace-fixes`)
**Date:** 2026-05-06
**Companion to:** `OCR_MOTOR_TERMINAL_GAPS.md` (Rule M for motor pins)

---

## TL;DR

Rule M synthesizes missing motor-pin siblings (`1U/1V/1W` triplets at
~230 px spacing).  The same OCR-coverage gap hits **phase-pin labels
(L1/L2/L3) on device family pins** — DBK, MSP, MOV, CONT all use L1/L2/L3
to label their 3-phase inputs and outputs.

Sheet 11/7 -DBK1 has the gap on its top pin row:

| Pin | OCR detected | Predicted from siblings |
|-----|--------------|-------------------------|
| L1 (top) | **— missing** | ~(410, 1216) |
| L2 (top) | (542, 1216) ✓ | |
| L3 (top) | (674, 1217) ✓ | |
| L1 (bot) | (408, 1348) ✓ | |
| L2 (bot) | (542, 1349) ✓ | |
| L3 (bot) | (671, 1348) ✓ | |

The bottom row is complete (3 of 3); the top row is missing L1 (2 of 3).

---

## Why this matters downstream

The line tracer's "shared-row" guard suppresses horizontal seeds when
3+ terminal-style labels share a y-row (within ±5 px) — a row of 3+
phase pins is a wire-rail / device-edge that shouldn't seed sideways.

For the DBK1 device on 11/7:

  Bottom row (3 anchors L1/L2/L3): shared-row triggers,
    seeds emitted are up/down only ✓
  Top row (2 anchors L2/L3): below SHARED_ROW_MIN_COUNT=3,
    shared-row does NOT trigger — left/right seeds get emitted
    and walk along the device's top horizontal edge ❌

User-visible result: the DBK1 device shows orange terminal-seed
horizontal arrows pointing into nothing on the top L2/L3 pins.
Same family of problem the original Rule M solved for motor pins on
sheet 10/102 (1U/1V triplet incomplete → -TR1 boundary sweep).

---

## Why Rule M doesn't already cover this

Rule M's algorithm (commit `1474047`):

```python
_MOTOR_TERMINAL_RE = re.compile(r"^([1-9])([UVWuvw])$")
```

Tightly scoped to motor terminals.  Phase pins (`^L\d$`, `^V\d$`)
don't match, so the row-completion logic never fires for them.

The geometry is otherwise identical:
- Pins always come in triplets (L1/L2/L3 for 3-phase devices)
- Spacing is regular within an instance (the device-family pin spacing)
- Two detected siblings is enough to derive both the spacing and the
  missing position

So generalizing Rule M's algorithm to phase pins is a small change.

---

## Proposed: extend Rule M (or add Rule M2) for phase-pin rows

### Algorithm — same as Rule M v1

```python
_PHASE_PIN_RE = re.compile(r"^([LV])([1-3])$")   # L1/L2/L3, V1/V2/V3

def rule_M_phase_pins(out: List[Dict]) -> List[Dict]:
    """Synthesize missing L1/L2/L3 (or V1/V2/V3) siblings the same way
    Rule M synthesizes motor-pin triplets.  Mirror of the motor-pin
    logic, just with a different regex and digit set."""
    phase_pins = [p for p in out
                  if _PHASE_PIN_RE.match(p.get("text_normalized") or "")]

    # Group by (letter_prefix, y_band) — letter prefix matters because
    # L1 on a 3-phase row should NOT pair with V1 on a separate row
    # even if their y is the same.
    groups = {}
    for p in phase_pins:
        m = _PHASE_PIN_RE.match(p["text_normalized"])
        letter = m.group(1)
        y_band = round(p["center_y"] / 15) * 15   # ±7-8 px tolerance
        groups.setdefault((letter, y_band), []).append(p)

    synthesized = []
    for (letter, _), siblings in groups.items():
        if len(siblings) != 2:
            continue   # need exactly 2 detected; 1 is too ambiguous,
                       # 3 means the row is complete already
        # Derive spacing from the 2 detected siblings
        s = sorted(siblings, key=lambda p: p["center_x"])
        d1, d2 = (int(_PHASE_PIN_RE.match(p["text_normalized"]).group(2))
                  for p in s)
        delta_x = (s[1]["center_x"] - s[0]["center_x"]) / (d2 - d1)
        # Find which digit is missing (1, 2, or 3)
        present = {d1, d2}
        missing = (set([1, 2, 3]) - present).pop()
        # Project x from the detected sibling
        anchor = s[0]
        anchor_d = d1
        miss_x = anchor["center_x"] + (missing - anchor_d) * delta_x

        # Build synthesized paragraph (mirror of Rule M's shape)
        synth = dict(anchor)
        synth["text_normalized"] = f"{letter}{missing}"
        synth["text_joined"] = synth["text_normalized"]
        synth["text_nospace"] = synth["text_normalized"]
        synth["x"] = int(miss_x - anchor["width"] / 2)
        synth["center_x"] = int(miss_x)
        synth["origin_idx"] = -1
        synth["rule"] = "M2"     # or extend M's rule tag
        synth["synthesized"] = True
        synth["synthesized_from"] = [s[0].get("origin_idx", -1),
                                     s[1].get("origin_idx", -1)]
        synth["tight"] = False
        synthesized.append(synth)

    return out + synthesized
```

### Optional — guard against unrelated 2-anchor rows

The 2-detected-pin pattern can occur on any row by accident (e.g. a
random `L2` and `L3` from different unrelated devices that happen to
land within ±15 px y). To reduce false positives, gate synthesis on
**device proximity**: only fire when the row's centroid lies within a
known device family's predicted pin region.

```python
def is_near_device_pin_region(p, device_anchors, max_dist=350):
    for d in device_anchors:
        if abs(p["center_y"] - d["center_y"]) > 200:
            continue
        # Within typical device pin x-range
        if 0 < p["center_x"] - d["center_x"] < max_dist:
            return True
    return False
```

Where `device_anchors` is the set of `-DBK*`, `-MSP*`, `-MOV*`,
`-CONT*` paragraphs.  This avoids synthesizing phantom phase pins on
unrelated parts of the schematic.

---

## Verification

After Rule M2 lands and CSVs regenerate, sheet 11/7 should show:

```
BEFORE
  L2 at (542, 1216)
  L3 at (674, 1217)
  L1 at (408, 1348)
  L2 at (542, 1349)
  L3 at (671, 1348)

AFTER
  L1 at (~410, 1216)   rule='M2', synthesized=True   ← NEW
  L2 at (542, 1216)
  L3 at (674, 1217)
  L1 at (408, 1348)
  L2 at (542, 1349)
  L3 at (671, 1348)
```

### Tracer side after Rule M2

`find_shared_row_ys` collects all TERM+PE anchors and groups them by
y. The new `L1` at y≈1216 makes the top-row count 3 → triggers
shared-row → horizontal seeds blocked on top L1/L2/L3 → DBK1 device
shows clean vertical-only seeds on both rows.

No tracer code change needed.

### Other sheets to check

A scan for partial L-rows on currently-loaded sheets:

| Sheet | Device | Top row | Bottom row |
|-------|--------|---------|------------|
| 11/7  | -DBK1  | 2 of 3 (L1 missing) | 3 of 3 ✓ |
| 11/8  | -MSP14A | (verify) | (verify) |

Worth running a quick audit pass after the rule is implemented — any
device with a 2-of-3 phase row gets fixed automatically.

---

## Cross-reference

- `OCR_MOTOR_TERMINAL_GAPS.md` — original Rule M investigation
  (motor-pin triplets), shipped as commit `1474047`.
- `OCR_LEADING_I_GAPS.md` — Rule N (leading-I wire stroke).
- `OCR_DEVICE_CABINET_GLUE_GENERALIZE.md` — Rule O follow-up
  (generalize beyond CONT).
- `OCR_MOTOR_ROW_CONTEXT.md` — Rule C row-context tiebreaker.
- This rule completes the row-completion family: motor pins (Rule M),
  phase pins (Rule M2 / proposed here).
