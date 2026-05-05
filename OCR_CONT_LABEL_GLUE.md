# OCR — Contactor Label Glued With Cabinet Modifier (Investigation Note)

**Branch:** `claude/friendly-mendel`
**Forwarded from:** line-tracer chat (`claude/trace-fixes`)
**Date:** 2026-05-05

---

## TL;DR

Google Vision is gluing contactor device labels with their `+E13`
cabinet modifier into a single OCR token. Sheet 11/8 has three
3-pole power contactors that all show this pattern:

| OCR text (current)   | Should be split into       | Position           |
|----------------------|----------------------------|--------------------|
| `-CONT10+E13`        | `-CONT10` and `+E13`       | (1879, 2248), bbox 227×87 |
| `-CONT24+E13`        | `-CONT24` and `+E13`       | (2959, 2249), bbox 241×86 |
| `-CONT22+E13`        | `-CONT22` and `+E13`       | (3945, 2149), bbox 237×91 |

Same shape of problem as the previously-investigated label-glue
artifacts (Rules J / K / L), but on a new device family.

---

## Context

### Where the data lives

```
/Users/josephgorenflo/Documents/traceagentmain/.claude/worktrees/friendly-mendel/
  pipeline_500dpi/
    11_sheet_8.png                   ← schematic image (after merge from pipeline-generalize)
    11_sheet_8_paragraphs.csv        ← OCR output (where the glue is)
```

(Section 11 paragraph CSVs are currently only in
`.claude/worktrees/pipeline-generalize/pipeline_500dpi/`. friendly-mendel
itself only carries section 10 CSVs — but the pipeline / rules apply
to both.)

### How to reproduce

```python
import csv
for row in csv.DictReader(open('pipeline_500dpi/11_sheet_8_paragraphs.csv')):
    t = (row.get('text_normalized') or row.get('text_joined') or '').strip()
    if 'CONT' in t.upper():
        print(t, int(float(row['center_x'])), int(float(row['center_y'])),
              int(float(row['width'])), int(float(row['height'])))
```

Output:
```
-CONT10+E13  1879 2248 227 87
-CONT24+E13  2959 2249 241 86
-CONT22+E13  3945 2149 237 91
```

The bbox heights (~87 px) are roughly 2× a normal label line (~45 px),
which is consistent with two stacked text lines being merged into one
paragraph by Vision's paragraph segmenter.

### Why this matters downstream

The line tracer's CONT family template now matches the glued form
permissively:

```python
CONT_FAMILY = {
    'label_regex': r'^-CONT[0-9]+(?:\+E[0-9]+)?$',
    ...
}
```

So traces still fire on the current CSV. But:

1. The seed-id sanitizer has to strip the `+E13` suffix to keep the
   downstream graph names clean (`CONT10_L1_top`, not
   `CONT10+E13_L1_top`).
2. Other templates that anchor on `+E13` cabinet labels (e.g. terminal
   blocks labelled `+E13` standalone elsewhere on the same sheet)
   never get a chance to match because the modifier got eaten by the
   contactor label.

The mapper / search-DB downstream consumers care about the device
identity ("`-CONT10`") and the cabinet location ("`+E13`") as
separate fields. Right now the cabinet info is buried inside the
device-label string.

---

## Proposed Rule — split CONT-glue paragraphs

```python
def rule_X_split_cont_modifier(filtered: List[Dict]) -> List[Dict]:
    """OCR sometimes merges a contactor device label with its
    cabinet/section modifier (e.g. '+E13') into one paragraph.

    When a paragraph token matches '^-CONT[0-9]+\+E[0-9]+$' AND the
    bbox height is roughly 2× a normal label line, split it into
    two paragraphs at the boundary between the two text lines.

    The two output paragraphs share the same x range; their y ranges
    split the original bbox top-half vs bottom-half.  Width is the
    full width of the original (a slight over-estimate but harmless;
    bbox is only used for label-region exclusion checks).
    """
    out = []
    for p in filtered:
        t = (p.get('text_normalized') or '').strip()
        m = re.match(r'^(-CONT[0-9]+)(\+E[0-9]+)$', t)
        if m and p['height'] > 60:    # roughly 2× line height
            base, mod = m.group(1), m.group(2)
            half_h = p['height'] / 2
            # Top line: device id (e.g. '-CONT10')
            p_dev = dict(p)
            p_dev['text_normalized'] = base
            p_dev['text_joined'] = base
            p_dev['height'] = half_h
            p_dev['center_y'] = p['y'] + half_h / 2
            p_dev['rule_X_applied'] = True
            p_dev['original_text'] = t
            # Bottom line: cabinet modifier (e.g. '+E13')
            p_mod = dict(p)
            p_mod['text_normalized'] = mod
            p_mod['text_joined'] = mod
            p_mod['height'] = half_h
            p_mod['y'] = p['y'] + half_h
            p_mod['center_y'] = p['y'] + half_h + half_h / 2
            p_mod['rule_X_applied'] = True
            p_mod['original_text'] = t
            out.append(p_dev)
            out.append(p_mod)
        else:
            out.append(p)
    return out
```

### Edge cases / guards

- **Don't fire on already-clean labels.** Pattern requires literal
  `+E\d+` suffix; clean `-CONT10` paragraphs don't match.
- **Don't fire on short bbox heights.** A `>60 px` height guard
  prevents misfires on single-line tokens that happen to contain `+E`.
- **The y-split is approximate.** Vision returns one bbox for the
  merged paragraph; we don't know the exact line-break y. Splitting
  the bbox in half is good enough for downstream consumers — the
  label center y on each half lands within ±15 px of where the actual
  glyph baseline is.

### Future-proofing

Other device families may have the same glue pattern with their own
modifiers. If so, generalize:

```python
PAT = re.compile(r'^(-[A-Z]+[0-9]+[A-Z]?)(\+[A-Z][0-9]+)$')
```

This catches `-CONT10+E13`, `-MSP14A+E13`, `-CB7+E20`, etc. Sheet
11/8 currently only has CONT-style glue; generalizing on demand.

---

## Verification

### Before Rule X

```
$ grep -c "+E[0-9]" 11_sheet_8_paragraphs.csv
   ~10   (most are `+E13` standalone tokens; 3 are glued `-CONT*+E13`)
```

### After Rule X (expected)

```
3 paragraphs added: '-CONT10', '-CONT24', '-CONT22'  (with new
                    `rule_X_applied=True`)
3 paragraphs replaced: the original '-CONT10+E13', etc., become
                       paragraphs labeled `+E13` (the bottom-line
                       half)
```

### On the line-tracer side after Rule X lands

The CONT family regex `^-CONT[0-9]+(?:\+E[0-9]+)?$` matches both
forms. So no tracer change needed once Rule X lands — the cleaner
input automatically produces cleaner seed-id names without the
`+E13` suffix to strip.

Re-run on sheet 11/8 should still produce 18 contactor seeds (3
devices × 6 pins) with identical positions. Diff vs current trace
output: zero.

---

## Cross-reference

- `OCR_LEADING_I_GAPS.md` — same family of problem (OCR producing
  malformed token), addressed by Rule N.
- `OCR_MOTOR_TERMINAL_GAPS.md` — missing-token problem, addressed by
  Rule M.
- `OCR_MOTOR_ROW_CONTEXT.md` — context-aware token correction
  (proposed Rule C extension).
- Rules J / K / L — split rules for other glue patterns (pin-row
  glue, leading `.` noise on xrefs, single-token `/NN.N-X` glue).
- Line-tracer worktree: `claude/trace-fixes` tip carries the new
  CONT family template; uncommitted changes pending until Rule X
  ships so we can verify both sides agree on the split form.
