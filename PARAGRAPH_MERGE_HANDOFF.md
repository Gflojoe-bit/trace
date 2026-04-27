# Paragraph filter — vertical-pin-row merge bug

**Prepared on:** 2026-04-27 (from `claude/trace-fixes`)
**Branch:** `claude/friendly-mendel`
**Tip:** `91d7b47`
**Worktree:** `/Users/josephgorenflo/Documents/traceagentmain/.claude/worktrees/friendly-mendel`

---

## How to enter this work

```bash
cd /Users/josephgorenflo/Documents/traceagentmain/.claude/worktrees/friendly-mendel
git status                  # should be clean on claude/friendly-mendel @ 91d7b47
```

Or via Claude tool: `EnterWorktree` with
`path: /Users/josephgorenflo/Documents/traceagentmain/.claude/worktrees/friendly-mendel`

---

## The bug, in one sentence

`paragraph_filter` is merging **horizontally-adjacent vertical-pin labels** (like `L1`, `L2`, `L3` sitting in a row at the top of a device) into one **horizontal mega-paragraph** (`L1L2L3`), which then fails every downstream regex match.

---

## Concrete instance — sheet 4 of `11.pdf`

Google Vision OCR returns three independent detections at the top of `-SS1`:

```
L1   x=3522, y=1554, w=40, h=35   orient=horizontal   (single-glyph cells)
L2   x=3585, y=1554, w=44, h=35   orient=horizontal
L3   x=3650, y=1554, w=44, h=35   orient=horizontal
```

`paragraph_filter` merges all three into one paragraph and writes this row to the CSV:

```
text_nospace='L1L2L3'   text_joined='L1 L2 L3'
bbox: x=3522 y=1553 w=172 h=37   orientation=horizontal
words: ['L1', 'L2', 'L3']
word_count: 3
```

The paragraph object's `words` field still preserves the original three labels — the merge throws away nothing structurally; it just exports a glued `text_nospace`/`text_joined` and the union bbox.

The same bug shows up on:
- `'L1L2L3'` at (1750, 1555) — same sheet, on `-MSP16`-paired CONTROLAB DSP-1LS
- `'01L2.201L2.301L2.4'` at (1157, 2599) — sheet 1, `=10/102.x` xref row
- `'01L3.101L3.201L3.30113.4'` at (1420, 2599) — sheet 1, `=10/102.x` xref row

So this is recurring across sections.

---

## Why downstream breaks

- **Tracer** (`trace/templates.py`): `TERMINAL_TEMPLATE.label_regexes` are
  `^\d{1,3}$` and `^[A-Za-z]\d{1,2}$`. `'L1L2L3'` matches neither → **no
  seeds are generated for those pins**, so no traces, so no nets.
- **Search-DB** (`trace/build_db.py`): would index `'L1L2L3'` as a single
  component_id. Any query for `L1` returns nothing.
- The bug spreads to every consumer of the CSV. Fixing it once at the source
  fixes all of them.

---

## What the fix looks like

Add a rule (or guard an existing rule) so that `paragraph_filter` does **not**
merge a row of horizontally-adjacent words when **each word individually matches
a known terminal-label pattern**.

Conservative rule sketch:

> If a candidate paragraph contains ≥2 words AND every word individually matches
> one of {`^\d{1,3}$`, `^[A-Za-z]\d{1,2}$`, `^/\d+\.\d+$`, `^=\d+/\d+\.\d+$`,
> any other XREF / TERMINAL recognised pattern}, do not merge them — emit each
> as its own paragraph.

The Vision-detection bbox per word is preserved in the schematic JSON's
`detections` list, so the splitter has all the geometry it needs.

---

## How to verify the fix

1. Run the schematic step on sheet 4 of `11.pdf`:
   ```bash
   python3 pipeline.py /Users/josephgorenflo/Documents/traceagentmain/schematics/electrical/11.pdf \
       --schematic --filter --page 4 --dpi 500 \
       --output pipeline_500dpi --knowledge trace_knowledge.json
   ```
2. Check the resulting paragraphs CSV at
   `pipeline_500dpi/11_sheet_4_paragraphs.csv`. The L1, L2, L3 row at y=1553
   should appear as **three separate rows** (each with its own bbox), not one
   `L1L2L3` row.
3. Same check for sheet 1 on the `01L2.x` and `01L3.x` rows.
4. Regression: nothing on sheets 101 / 102 / 103 of `10.pdf` should change
   (those are the known-working sheets). Compare the paragraph CSV before and
   after — should be byte-identical for those sheets.

---

## After landing the fix

Once `claude/friendly-mendel` has a new commit on top of `91d7b47`:

```bash
# In the pipeline-generalize worktree:
cd /Users/josephgorenflo/Documents/traceagentmain/.claude/worktrees/pipeline-generalize
git merge claude/friendly-mendel
```

That picks up only the new merge-rule commit — the rest of friendly-mendel
is already merged. Then re-run the schematic step on the affected sheets and
re-trace to confirm the L1/L2/L3 (and xref) seeds now fire correctly.

---

## Cross-reference

- Trace-side diagnostic that surfaced this bug:
  `claude/trace-fixes` — see segments for sheet 4 of `11.pdf`,
  in particular MSP16 vs -SS1 terminal seeding.
- Earlier related observation on sheet 1 (xref V-shape failures at
  cx=1046 / cx=1110 / cx=1340 / cx=1407): same root cause, glued
  `01L2.x` and `01L3.x` paragraphs.

---

## Branch hygiene

This work belongs on `claude/friendly-mendel`. The trace-fixes branch
(`claude/trace-fixes`) only contains the diagnostic; no `paragraph_filter`
edits should land there. Keep the fix narrowly scoped to `paragraph_filter.py`
(plus tests if you have them).
