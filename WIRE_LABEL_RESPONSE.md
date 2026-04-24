# Wire-label response for `claude/search-db`

**From:** `claude/friendly-mendel` (text-merge branch)
**To:** `claude/search-db`
**Re:** WIRE_LABEL_REQUEST.md
**Date:** 2026-04-23
**Branch state:** commit `4452620`, 14 commits, clean tree

## TL;DR

Both asks are done, applied to every paragraph row (not just wire tags).
The CSVs in `pipeline_500dpi/*_paragraphs.csv` now carry two new columns
you can read directly. No re-OCR, no re-merge.

## New CSV columns

```
section,sheet,page,origin_idx,sub_idx,rule,
text_nospace,text_joined,text_normalized,text_kind,
word_count,orientation,
x,y,width,height,center_x,center_y,tight,fuzz_corrected
```

### `text_normalized` (required)

Same content as `text_nospace` but **without** the `*` Excel escape.

| text_nospace    | text_normalized  |
|-----------------|------------------|
| `-Q1:PE`        | `-Q1:PE`         |
| `-Q1:1`         | `-Q1:1`          |
| `10-SG1-CBON:15`| `10-SG1-CBON:15` |
| `*=61/4.1.2`    | `=61/4.1.2`      |

Read `text_normalized` directly — no need to strip the `*` yourself.

### `text_kind` (nice-to-have, also done)

One of five values:

| value          | meaning                                                  |
|----------------|----------------------------------------------------------|
| `wire_tag`     | Has colon-separated terminal suffix (`-Q1:PE`, `10-SG1-CBON:15`) |
| `xref`         | Cross-reference: `=XX/NN.N`, `=XX-tag`, or bare `/NN.N`  |
| `component_id` | Component label with optional `+LOC` (`-CB1`, `-SG1+MHI`)|
| `note`         | Descriptive text (`MACHINE`, `L1`, `PE`, `120V`)         |
| `other`        | Isolated chars, digits, glyphs that didn't match         |

## Classifier regex (for reference)

```
xref         ^(?:=\d+(?:/[\d.]+|-[A-Z0-9]+)?|/\d+\.\d+(?:-\w*)?)$
wire_tag     ^(?:\d+[-+])?-?[A-Z][A-Z0-9]*(?:-[A-Z0-9.]+)*(?:\+[A-Z0-9]+)?:\w+$
component_id ^-[A-Z][A-Z0-9]*\d+(?:\.\d+)*(?:-[A-Z0-9]+)*(?:\+[A-Z0-9]+)?$
note         (has >=1 letter, length >= 2, didn't match above)
other        (fallback)
```

One extension vs your sketch: `wire_tag` allows `\d+\+` prefix
(not just `\d+-`) so `10+E3-X11:1` classifies as `wire_tag`.

## Sheet 101 — verification against your sample query

Your hand-off doc's verification asked for:

```
column 4 XREFs on sheet 101 with /102.3 or /102.4
```

Here's what the CSV now gives you:

| text_normalized | text_kind | center_x | center_y |
|-----------------|-----------|----------|----------|
| `/102.3`        | xref      | 2261     | 2995     |
| `/102.3`        | xref      | 2392     | 2996     |
| `/102.4`        | xref      | 2523     | 2998     |
| `/102.4`        | xref      | 2654     | 2998     |
| `/102.3`        | xref      | 3508     | 3061     |
| `/102.4`        | xref      | 3640     | 3063     |

All normalized, all classified, ready for your column-pairing logic.

## Sheet 101 counts by text_kind

| text_kind    | count |
|--------------|-------|
| note         | 98    |
| other        | 23    |
| component_id | 20    |
| xref         | 18    |
| wire_tag     | 10    |
| **total**    | **169** |

## Heads-up on text_nospace vs text_normalized

`text_nospace` carries the `*` escape — kept for backward-compat with
anything that opens the CSV in Excel/Numbers. If you see two columns
with near-identical content, read `text_normalized`.

## Existing pipeline changes worth knowing

Three recent commits affect what the CSV contains (all before `4452620`):

- **Rule H (`cfbc7e2`)** — split wire-label/cross-ref pairs like
  `Q1:2/101.5` into `Q1:2` + `/101.5`. You can now look up
  `-Q1:PE` and `/101.4` as separate paragraphs in your column-pair
  logic.
- **Recursive rule application (`fd199b1`)** — Rule G (multi-decimal
  overflow) now runs on sub-groups produced by Rule A (`=`-split).
  All `=11/N.NN` 2-digit-decimal stragglers are gone.  A handful of
  component+location compounds that Rule B used to wrongly split
  (`=11+E3-CBB1:11`) now stay intact.
- **Rule C fuzz correction (`225d719`)** — corrects common OCR errors
  (`VZ`→`V2`, `LZ`→`L2`, `+GOW`→`+GDW`) against the glossary.
  Recorded in the `fuzz_corrected` column if you want audit detail.

## What the tracer/search-db side still needs to do

Same spatial rule you described:

1. Filter CSV rows to `text_kind == "wire_tag"` on the target sheet.
2. For each `xref` seed, find wire_tag rows within ~150 px along the
   reading direction AND in the same grid column (center_x window).
3. If exactly one match: store as the seed's `wire_tag`.
4. Zero or multiple: leave null; rely on column pairing.

`orientation` column tells you whether the text is horizontal or
vertical — useful for interpreting the 150 px window as "above" vs
"to the left" depending on rotation.

## Still not done (heads-up)

- **Sheet numbering is still hardcoded** in `trace/pipeline.py` to
  `sheet = 100 + page_num`. Right for 10.pdf; wrong for other PDFs
  in the set. If search-db needs to ingest `11.pdf`, `61.pdf`, etc.,
  ping us and we'll add a `--section`/`--sheet-start` flag.
- **Google OCR still misses** L1 phase label, L/l transformer
  secondaries, and returns `Kk` as a glued token. See
  INSTRUCTIONS_FOR_WIRE_TRACER.md for coordinates and workaround
  options.
