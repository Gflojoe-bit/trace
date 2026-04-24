# Instructions for the wire-tracer branch

**Context:** The text-merge branch (`claude/friendly-mendel`) now produces
clean cropped PNGs alongside the filtered paragraphs CSV you asked for.
The wire tracer on `quizzical-jang` can read both without any coordinate
translation.

---

## What you get, per sheet

Location: `pipeline_500dpi/` (mirrored to `/Users/josephgorenflo/Documents/traceagentmain/pipeline_500dpi/`)

```
10_sheet_101.png              ← clean crop, 5183x3342 RGB, 500 DPI   (NEW)
10_sheet_101_paragraphs.csv   ← filtered paragraphs
10_sheet_101_annotated.png    ← boxes drawn (optional, only with --annotate)

10_page_1_schematic.json      ← raw + filtered data for this page
```

Same trio exists for sheets 102 and 103.

- **Byte-identical** to the PNG Google Vision OCR'd on (sha256 verified).
- **Same coordinate system** as the CSV — zero translation needed.
- Top-left of the PNG = `(0, 0)` = `x=337, y=415` on the original full
  page at 500 DPI (from `boundary_dimensions.json`).

---

## CSV schema — what the tracer needs to read

Header (current):
```
section,sheet,page,origin_idx,sub_idx,rule,text_nospace,text_joined,
word_count,orientation,x,y,width,height,center_x,center_y,tight,
fuzz_corrected
```

Key columns for anchor loading:

| Column              | Meaning                                              |
|---------------------|------------------------------------------------------|
| `text_nospace`      | Text joined without spaces (e.g. `=61/33.3`, `-CB1`) |
| `text_joined`       | Text with spaces (e.g. `=61 / 33.3`)                 |
| `x, y`              | Top-left of bounding box (in cropped PNG coords)     |
| `width, height`     | Bbox dimensions                                      |
| `center_x, center_y`| Precomputed bbox center                              |
| `orientation`       | `horizontal` or `vertical`                           |
| `rule`              | `''` if unchanged, `A/B/F/G/H` if split              |
| `tight`             | `True` if bbox came from glyph detections            |
| `fuzz_corrected`    | Semicolon-separated list of `orig->fixed` (Rule C)   |

**Note for `load_text_anchors()`:** the old CSV had a `text` column.  The
new CSV has `text_nospace` and `text_joined` instead.  Use `text_nospace`
for anchor lookups (`-CB1`, `-PB1`, `=61/33.3`, etc.) — that's the clean
merged form.

Fields starting with `=` are prefixed with `*` in the CSV to prevent
Excel/Numbers from interpreting them as formulas.  Strip the leading `*`
if present before matching:
```python
text = row["text_nospace"]
if text.startswith("*"):
    text = text[1:]
```

**`fuzz_corrected` column** — semicolon-separated list of
`original->fixed` pairs if Rule C corrected any Google Vision OCR
errors in this paragraph.  For example `VZ->V2;GOW->GDW`.  The
`text_nospace` and `text_joined` fields already carry the corrected
form — this column is just an audit trail.  Paragraphs with no
corrections have an empty value here.

---

## What's clean in the CSV now (won't need merging)

Cross-refs and wire labels come through as single tokens:
- `=61/33.3`, `=61/32.3`, `=71/106.2`, `=41/109.3`, `=61/4.1.2`
- `-CB1`, `-PB1`, `-SG1`, `-FDS1`, `-HTR1`, `-PM1`
- `-W7007`, `-W2061`, `-W1902`, `-W1944`, `-W2702`, `-W2035`, `-W1884`
- `-SG1+MHI`, `-FDS1+GDW`, `-X100+GDW`...`-X500+GDL` (component+location
  kept compound — see "anchor tips" below)

Sheet 101 dropped from 312 raw rows to **169 filtered rows**.

---

## Anchor tips

### Cross-refs split out from tails
Rules A and B break things like `=61/33.3L2-10PM1` into `=61/33.3` plus
`L2-10PM1` — two separate rows with their own tight bboxes.  If the
tracer previously had to do character-level splitting to find
`=61/33.3`, that's no longer needed.

### Component+location kept compound
`-SG1+MHI`, `-FDS1+GDW`, etc. are kept as single paragraphs because they
carry real information (component identity + physical location).  If
the tracer needs `-SG1` alone as an anchor, you'll have to string-match
the prefix against the compound `text_nospace`.  Don't re-split these
on the tracer side — we deliberately keep them.  If template matching
fails on a component+location, flag it and we'll extract glyph-level
sub-boxes in the merge branch rather than splitting.

### Multi-decimal addresses preserved
`=61/4.1.2` is kept intact because amended schematics use `YY.Z.W`
addresses legitimately (sheet 101 AND sheet 101.1 coexist).  If the
tracer ever needs to split these, talk to the merge branch first.

### Digit-only terminal groups are split
`15161718` becomes four separate anchors (`15`, `16`, `17`, `18`), each
with a tight bbox.  `56` becomes two (`5`, `6`).

### Wire label + sheet cross-ref are split (Rule H)
When a wire label sits next to a sheet cross-ref and Google Vision
glues them into one paragraph, Rule H splits them into two anchors
using tight glyph bboxes.  Example patterns on sheet 102:

  'Q1:2/101.5'      -> 'Q1:2'   + '/101.5'
  '-Q1:PE/101.4'    -> '-Q1:PE' + '/101.4'
  '10-120V:6/103.1' -> '10-120V:6' + '/103.1'

The cross-ref tail keeps its leading '/' so it matches the same
format as standalone cross-refs ('/101.4', '/101.5' elsewhere on the
sheet).  Works for both vertical ('Q1:2/101.5' at top of sheet where
wire heads down) and horizontal ('10-120V:6/103.1') layouts.

Guards: paragraphs starting with '=' (cross-refs) are never split
this way, and tails must match '\d+\.\d+' — so specs like
'4160V3PHASE/60Hz' and '3/0AWG' stay intact.

### OCR character substitutions auto-corrected (Rule C)
Google Vision makes a handful of single-character substitution errors
on short labels.  Rule C corrects them against three known sets:

- **Phase labels**: `{L1, L2, L3, PE, N}`
- **Voltage inputs**: `{V1, V2, V3}`
- **Locations**: 61 entries from the glossary

Verified corrections on sheet 101:
- `VZ` -> `V2`   (V2 voltage input on PM1; Z read as 2)
- `LZ` -> `L2`   (L2 phase label inside `L2-SPARE-HVR-GCS`)
- `PO` -> `PE`   (ground symbol graphic, possibly not real text —
                  flagged via `fuzz_corrected` column)

Rule C only corrects when the token looks like it **should** be a
member of a known set (shape classifier), so arbitrary text like
`MAIN`, `AWG`, `HVR`, component codes etc. are not mutated.  When
multiple candidates are distance 1 away, a tiebreaker prefers
substitutions that match known Google Vision confusion pairs
(2<->Z, O<->D, G<->C, 0<->O, 1<->I, 5<->S, 8<->B, 6<->G).

Bounding boxes are unchanged.  Any corrected paragraph still points
to the same pixels — only the text string is cleaned up.

---

## Known OCR gaps (NOT filter-fixable)

The filter can split glued paragraphs and correct character errors,
but it cannot recover text that Google Vision never returned.  On
sheet 101, these labels are visible in the image but absent from the
CSV:

| Missing on sheet 101 | Where | Expected bbox (rough) |
|----------------------|-------|------------------------|
| `L1` | left bus bar, phase label | ~(2400, 1466) |
| `L`  | CT1 secondary (×3 across CT1/CT2/CT3) | ~(2480, 780) etc. |
| `l`  | CT1 secondary output (×3 across CT1/CT2/CT3) | ~(2540, 780) etc. |

Additionally Google returned `Kk` as a single 2-char token for each
of the 3 CT transformer primaries (at x≈2363/2428/2494, y≈701/898/1096).
Those are really **two** labels (`K` primary + `k` secondary) stacked
tightly together.  They are not split by any rule today — no existing
rule targets `<UpperCase><lowercase>` same-letter glues.

If the tracer needs these anchors, options are:
1. Template-match them relative to a known landmark (e.g. the closest
   `Kk` paragraph + a fixed offset for L/l).
2. Run a second OCR pass on a narrow crop with different settings.
3. Add a rule on the merge branch to split `Kk`-style pairs.  Worth
   doing if 2+ sheets have this problem consistently.

---

## How to reproduce

From the `friendly-mendel` worktree:

```
python pipeline.py schematics/electrical/10.pdf \
  --schematic --dpi 500 --filter --annotate \
  --output pipeline_500dpi --knowledge trace_knowledge.json
```

The clean PNG is emitted whenever `--filter` runs — `--annotate` is
independent (only controls the annotated visualization).

---

## Known gotchas if you run on other PDFs

**Sheet numbering is hardcoded** to `sheet = 100 + page_num` in
[trace/pipeline.py](trace/pipeline.py).  True for `10.pdf`
(sheets 101, 102, 103).  Almost certainly **wrong for other PDFs** —
`11.pdf` probably has sheets 201+, `61.pdf` has 3301+, etc.

**Section code defaults to `=10`** — wrong for any other PDF.

Neither is exposed as a CLI flag yet.  Easy fix if you need it: add
`--section` / `--sheet-start` flags, or have the pipeline auto-detect
from the RED zone catalog (which already extracts both correctly per
page).  Tell the merge branch and we'll add it.

---

## Branch state on `claude/friendly-mendel`

12 commits, last one `cfbc7e2`:

```
cfbc7e2  Add Rule H — split wire label glued to sheet cross-ref
d9fd98f  Update wire-tracer instructions for Rule C + missing-label gaps
225d719  Add Rule C — fuzz-correct OCR errors against known label sets
616744a  Add INSTRUCTIONS_FOR_WIRE_TRACER.md
765a454  Save clean cropped schematic PNG per page for downstream tracers
e5b0479  Add pipeline outputs to .gitignore, clean up superseded scripts
eb09930  Add diagnostic scripts for paragraph rules and digit gaps
4c88357  Fix DPI-stale cache bug in PDF renderer
b24f213  Wire paragraph filter and annotator into extract_schematic_text
1ec955f  Add annotator module for drawing filtered text boxes
e910bd3  Add paragraph_filter module with split rules A, B, F, G
5c99fc9  Add paragraph-level parsing to Google Vision OCR
```

Not pushed — stays local per current policy.

## Current filtered counts (post-Rule H)

- Sheet 101: 169 paragraphs (7 splits: 3A, 2B, 2F, 0G, 0H, 3 Rule C corrections)
- Sheet 102: 211 paragraphs (3 splits: 0A, 0B, 0F, 0G, 3H, 0 C corrections)
- Sheet 103: 110 paragraphs (no splits)

## Regression status

All existing rules continue to fire on the same paragraphs they did
before Rule H was added. Rule H is purely additive and only touches
paragraphs that start with non-'=' characters.
