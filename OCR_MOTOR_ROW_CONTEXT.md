# OCR — Motor-Terminal Row Context Gaps (Investigation Note)

**Branch:** `claude/friendly-mendel`
**Forwarded from:** line-tracer chat (`claude/trace-fixes`)
**Date:** 2026-05-03

---

## TL;DR

Sheet 10/103 has motor terminals `3u`, `3v`, `3w` visible on the
schematic in a row near y=923, with the standard ~230 px spacing.
Of those three:

| Pin | Expected position | OCR actually saw |
|-----|-------------------|------------------|
| `3u` | ~(1167, 923) | **`Bu` at (1165, 919) — Rule C mapped to `8u`** ✗ |
| `3v` | ~(1397, 923) | **(missing entirely)** |
| `3w` | ~(1627, 923) | `3W` at (1627, 923) ✓ |

So one terminal is **wrongly corrected** by Rule C, one is **dropped
entirely** by Vision, and only one survives intact.

This compounds two known OCR pathologies with a third:

1. **Glyph drop** (same as `1U/1V/4V/4W` on sheet 102) → fixed by Rule M
2. **Leading-`I` wire-stroke artifact** (same as `IX1/IPE/IGN`) → fixed by Rule N
3. **NEW: Rule C correction picks the wrong target when the OCR token
   is genuinely ambiguous** (`Bu` could plausibly be `3u` or `8u`;
   the global known-set picks one without considering page context)

The user-visible effect: on sheet 10/103, the line tracer seeds only
`3W`'s pin, missing `3u` and `3v` entirely. The trace through this
3-phase motor block is incomplete.

---

## Why this matters downstream

With the wrong-correction `Bu → 8u`:

- `8u` looks like a terminal in motor `8` to the tracer.
- The motor-row shared-row guard counts terminals by digit-prefix
  group at a given y-row. With `8u` standing alone (no `8v`/`8W`
  siblings) and only one `3*` terminal (`3W`), no shared row hits
  the ≥3 threshold.
- Horizontal seeds get emitted from `3W` and `8u` (no shared-row
  block) — though in this case the geometry happens to make them
  dead-end fast, so no `-TR1`-style sweep.

With Rule C corrected to `Bu → 3u` AND `3v` synthesized:

- 3 anchors at y=923 with prefix `3`: `3u`, `3v`, `3W`. Shared-row
  triggers. Vertical-only seeds. Each emits a clean trace into its
  motor coil and through to whatever downstream device it lands on.

---

## Root cause: Rule C is context-blind

Current Rule C (per the known-set extension committed as `1d4c83b`):

```
Zu → 2u   (always)
ZW → 2W   (always)
Bu → 8u   (always)
```

These mappings are **page-global** — Rule C looks at one token at a
time without considering its neighbors on the same row. On sheet
10/102 the rule is right (the schematic there has motor `8` with pins
`8u/8v/8W`). On sheet 10/103 the rule is wrong (the schematic there
has motor `3`).

Rule C doesn't currently have any way to break ties. It picks one
target per known-set entry and applies it everywhere.

---

## Proposed Rule C extension — row-context tiebreaker

When a token like `Bu` has multiple plausible Rule C corrections
(e.g. `3u` and `8u`), prefer the correction whose digit-prefix
matches a detected sibling on the same row (cy ± 15 px).

```python
# Sketch — pseudocode

ROW_AMBIGUOUS_CORRECTIONS = {
    'Bu': {'8u', '3u'},        # B → 8 or 3
    # ... extend as we encounter more
}

def rule_C_with_row_context(paragraphs):
    motors_by_row = group_motor_terminals_by_y(paragraphs, ±15)
    for p in paragraphs:
        t = p['text']
        if t in ROW_AMBIGUOUS_CORRECTIONS:
            candidates = ROW_AMBIGUOUS_CORRECTIONS[t]
            row_siblings = motors_by_row.get(p['cy_band'], [])
            sibling_digits = {s['text'][0] for s in row_siblings if s is not p}
            # Prefer correction whose digit matches a row sibling
            for cand in candidates:
                if cand[0] in sibling_digits:
                    p['text_normalized'] = cand
                    p['fuzz_corrected'] = f'{t}->{cand}'
                    p['rule_C_context'] = True
                    break
            else:
                # Fallback: keep the existing global mapping
                ...
```

### Verification

After Rule C row-context, sheet 10/103 should show:

| token | row siblings | resolved correction |
|-------|--------------|---------------------|
| `Bu` at (1165, 919) | `3W` at (1627, 923) | `Bu → 3u` ✓ |

Sheet 10/102 unaffected — the `Bu` (if any was OCR'd) would still
have an `8*` row sibling and resolve to `8u`.

### Guards

- Only fire when the row has ≥1 already-detected, non-ambiguous
  motor-terminal sibling.
- If no sibling exists in the row, fall back to the existing global
  default (don't introduce new ambiguity).
- Keep the audit trail: emit `rule_C_context=True` on the paragraph
  when this branch fires, alongside `fuzz_corrected`.

---

## Companion: Rule M extension for "1 detected sibling" rows

Even with Rule C row-context fixing `Bu → 3u`, sheet 10/103 ends up
with detected siblings `3u` (1165) and `3W` (1627) — only 2 of 3.
Rule M as it stands today still requires the *sheet* to have at least
one row with 2+ siblings to derive spacing. After Rule C row-context,
sheet 10/103 finally has such a row (the `3*` row with 2 siblings),
so Rule M can derive spacing locally and synthesize `3v` at (1397,923).

So **Rule M may need no extension** — just Rule C row-context, and
Rule M's existing logic kicks in naturally because there are now
2 siblings on the `3*` row.

If we ever encounter a sheet with ZERO 2+-sibling rows (e.g. all
motor instances drop to 1 detected pin), Rule M would still skip
synthesis. At that point a hardcoded fallback spacing of 230 px
becomes a reasonable last-resort heuristic. Not needed today.

---

## Verification on the line-tracer side

Once both fixes land:

1. Sheet 10/103 motor row at y≈923 has 3 anchors: `3u`, `3v`, `3W`.
2. Tracer's `find_shared_row_ys` picks up the row with 3 motor pins.
3. `3u/3v/3W` get up/down seeds only (horizontal blocked).
4. Each pin's vertical seed walks up the motor coil wire and down
   to whatever downstream device handles the phase.

The line tracer code itself **needs no changes** — same outcome as
Rules M and N (fix OCR coverage → tracer behaviour follows).

---

## Cross-reference

- `OCR_MOTOR_TERMINAL_GAPS.md` — original missing-sibling investigation
  (sheet 10/102), addressed by Rule M.
- `OCR_LEADING_I_GAPS.md` — leading-`I` wire-stroke artifact, addressed
  by Rule N.
- Commit `1d4c83b` — Rule C extension that introduced the global
  `Bu → 8u` mapping (correct for sheet 10/102, wrong for sheet 10/103).
- This document is the third in the series of OCR-coverage gaps that
  the line tracer surfaces but text-merge needs to handle.
