# OCR — Leading-`I` Glyph Artifacts (Investigation Note)

**Branch:** `claude/friendly-mendel`
**Forwarded from:** line-tracer chat (`claude/trace-fixes`)
**Date:** 2026-05-03

---

## TL;DR

Google Vision is reading a **thin vertical wire stroke immediately to
the left of a label** as the letter **`I`** and prepending it to the
label text. The result is an OCR-only token that doesn't match any
template regex — so the line tracer skips that anchor entirely.

| Sheet | OCR text | Should be | Position | Tracer impact |
|-------|----------|-----------|----------|---------------|
| 11/2  | `IX1`    | `X1`      | (4381, 396) | terminal seed missing → no trace |
| 10/101 | `IPE`   | `1PE`     | (1007, 1978) | PE wire-label seed missing |
| 10/102 | `IPE`   | `1PE`     | (3265, 1413) | PE wire-label seed missing |
| 10/101 | `IGN`   | `1GN`/`GN`| (1008, 1635), (4291, 1769) | no template match either way — cosmetic only |
| 10/103 | `IGN`   | `1GN`/`GN`| (4981, 1635) | cosmetic only |

Six instances total across all currently-loaded sheets. The handoff
doc already noted this for `IPE` ("user said 'deal with later'") —
the same artifact class also bites `IX1` on sheet 11/2 in a way that
causes a visible difference between sheets 11/1 and 11/2.

This is the same shape of problem as the missing-motor-terminal gap
that Rule M addressed: **OCR drops or distorts a label, the bare label
matches a template regex, but the distorted token doesn't, so the
tracer never seeds it.**

---

## Why this matters downstream

### Concrete user-visible difference: 11/1 vs 11/2

In the meter region near (4385, 396) on both sheets, sheet 11/1 traces
a vertical wire from `X1` down through the symbol body. Sheet 11/2
shows the same schematic geometry but **no trace** — because the OCR
reads `IX1` instead of `X1` and the TERMINAL regex
(`^[A-Za-z]\d{1,2}$`) doesn't match a 3-character token starting with
two letters.

User noticed this comparing the two sheets' `all_templates_trace.png`
files side-by-side. It looks like a tracer regression but it isn't —
the tracer is doing the right thing given the OCR data it sees.

### `IPE` cases

Both `IPE` instances should be `1PE` (a wire label). After correction,
they would match the PE_WIRE_LABEL regex
(`^(?!PE$|PE-busbar$)[A-Za-z0-9\-:]+PE$`) and get seeded. Currently
they're floating anchors with no template fire.

### `IGN` cases

Probably `1GN` (ground reference label). No template currently fires
on `1GN` or `GN` either, so the tracer impact is zero — these are just
noisy entries in `paragraphs.csv`. Worth normalizing for cleanliness
even if it doesn't change tracer output.

---

## Why is this happening?

The pattern looks like:

```
|X1     <- thin vertical wire one stroke wide, immediately left of
            the "X1" glyph; OCR clusters them into one paragraph
            and reads "IX1"
```

For `IPE` / `IGN` the leading character is plausibly a **digit `1`**
that lost its serif and got read as `I`. Both glyphs are 1-pixel-thin
vertical strokes at this resolution; without distinguishing serif
or top/bottom horizontal the classifier picks the more common letter.

This is exactly the same OCR pathology as the motor-terminal gap from
the previous note — a thin/ambiguous glyph in a busy region gets
misread or dropped.

---

## Proposed Rule N — strip leading `I` when bare label matches a known pattern

```python
def rule_N_strip_leading_I(filtered: List[Dict]) -> List[Dict]:
    """Strip a leading 'I' character from labels where doing so produces
    a token that matches a known template regex. The leading 'I' is
    almost always a thin vertical wire stroke (or '1' read as 'I')
    bordering the actual label."""
    KNOWN_PATTERNS = [
        re.compile(r'^[A-Za-z]\d{1,2}$'),       # X1, V2, K3 — terminals
        re.compile(r'^\d{1,3}$'),                # 1, 14, 100 — terminals
        re.compile(r'^\d[uvwpUVWP]$'),           # 2u, 4U, 3P — motor pins
        re.compile(r'^[A-Za-z0-9\-:]+PE$'),      # 1PE, 10HTR1PE — PE wire labels
        re.compile(r'^[A-Za-z0-9]+GN$'),         # 1GN, GN — ground refs (optional)
    ]

    for p in filtered:
        t = (p.get('text_normalized') or '').strip()
        if not t.startswith('I') or len(t) < 2:
            continue
        bare = t[1:]
        if any(rx.match(bare) for rx in KNOWN_PATTERNS):
            p['text_normalized'] = bare
            p['rule_N_applied'] = True
            p['original_text'] = t
            # NB: don't touch text_joined/x/y/width/height — bbox
            # geometry is fine, only the text was wrong.
    return filtered
```

### Guards

The pattern `^I[A-Za-z0-9]+$` is conservative — it only fires when the
token starts with literal `I` and the bare-version (after stripping)
matches a template. This avoids:

- legitimate `I` words (`IN`, `IS`, etc.) — none would match the
  bare-version regexes
- multi-letter labels that legitimately start with `I` (none in our
  schematic library)

### Downstream verification

After running Rule N over current paragraphs CSVs, expected changes:

| Sheet | Before | After |
|-------|--------|-------|
| 11/2  | `IX1` | `X1` ✓ |
| 10/101 | `IPE` ×1 | `1PE` ✓ |
| 10/102 | `IPE` ×1 | `1PE` ✓ |
| 10/101 | `IGN` ×2 | `1GN` (no template, cosmetic) |
| 10/103 | `IGN` ×1 | `1GN` (cosmetic) |

After Rule N: re-run line tracer on 11/2 — should produce the same
trace as 11/1 in the (4380, 400) area.

Run on 10/101 and 10/102 — `1PE` will pick up PE_WIRE_LABEL seeds
(2 directional seeds along the wire axis).

---

## Cross-reference

- `OCR_MOTOR_TERMINAL_GAPS.md` — similar OCR artifact class (missing
  labels), addressed by Rule M.
- `LINE_TRACER_HANDOFF.md` "Open threads / known issues" #1 — original
  IPE note ("user said 'deal with later'"). This rule resolves it.
- Line-tracer commit `dacb0ca` (motor-pin regex) and friendly-mendel
  commit `1474047` (Rule M) — same pattern of fix-OCR-coverage-and-
  tracer-comes-along-for-the-ride.
