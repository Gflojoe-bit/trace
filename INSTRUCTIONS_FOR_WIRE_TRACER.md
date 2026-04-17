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

Header (new):
```
section,sheet,page,origin_idx,sub_idx,rule,text_nospace,text_joined,
word_count,orientation,x,y,width,height,center_x,center_y,tight
```

Key columns for anchor loading:

| Column          | Meaning                                              |
|-----------------|------------------------------------------------------|
| `text_nospace`  | Text joined without spaces (e.g. `=61/33.3`, `-CB1`) |
| `text_joined`   | Text with spaces (e.g. `=61 / 33.3`)                 |
| `x, y`          | Top-left of bounding box (in the cropped PNG coords) |
| `width, height` | Bbox dimensions                                      |
| `center_x, center_y` | Precomputed bbox center                         |
| `orientation`   | `horizontal` or `vertical`                           |
| `rule`          | `''` if unchanged, `A/B/F/G` if split                |
| `tight`         | `True` if bbox came from glyph detections            |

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

8 commits, last one `765a454`:

```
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
