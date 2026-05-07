# Regression tester — quickstart for a new session

## What it is

A pipeline-end-to-end regression check covering 8 sheets across sections 10
(101/102/103) and 11 (1/2/3/4/5). It runs:

```
PDF → catalog (RED-zone OCR) → schematic (GREEN-zone OCR + paragraph filter)
    → tracer (templates + crosshair walker) → mapper (segments → nets)
    → scan-based rectangle detector
```

…then compares paragraph / segment / net / bus / dot / rectangle counts to
expected baselines in `golden/<sheet>/counts.json`. Any drift = a sheet fails.

## Where it lives (all 4 active branches)

The regression infrastructure is committed and propagated across all four
active worktree branches. Pick whichever matches the work you're doing:

| Worktree path | Branch | Use for |
|---|---|---|
| `.claude/worktrees/pipeline-generalize` | `claude/pipeline-generalize` | Cross-branch coordination, merges, releases |
| `.claude/worktrees/friendly-mendel`     | `claude/friendly-mendel`     | Paragraph-filter rules (text processing) |
| `.claude/worktrees/trace-fixes`         | `claude/trace-fixes`         | Templates, family resolvers, line tracer |
| `.claude/worktrees/rectangle-fixes`     | `claude/rectangle-fixes`     | `detect_rectangles_scan.py` rectangle finder |

Files (identical in every worktree, kept in sync via merges):

```
scripts/check_golden.py   — the runner
scripts/check_text.sh     — friendly-mendel wrapper (forces full pipeline)
golden/manifest.json      — 8-sheet catalog (pdf, page, note per sheet)
golden/<sheet>/counts.json — expected counts per sheet
golden/NOTES.md           — drift / re-baseline checkpoint history
```

## How to run

From any of the four worktrees:

```bash
cd /Users/josephgorenflo/Documents/traceagentmain/.claude/worktrees/<branch>
python3 scripts/check_golden.py                  # all 8 sheets
python3 scripts/check_golden.py 11_sheet_4       # one sheet (fast iteration)
python3 scripts/check_golden.py --skip-pipeline  # reuse existing CSVs (no re-OCR)
```

For text-processing work specifically (`claude/friendly-mendel`), use the
wrapper that forces full pipeline runs (paragraph-filter changes invalidate
cached CSVs):

```bash
scripts/check_text.sh                    # all 8 sheets, full pipeline
scripts/check_text.sh 11_sheet_4         # one sheet
```

Cost per full run: ~$0.06 in Google Vision API calls + ~3-5 minutes wall time.
With `--skip-pipeline`: ~30 seconds, $0.

## Output

Per-sheet PASS / FAIL with a final summary:

```
[10_sheet_101] main-bus + CB1, original golden
  PASS  {'paragraphs': 169, 'segments': 125, 'nets': 71, ...}

[11_sheet_4] Rule K case (-SS1 + CONTROLAB pin rows)
  FAIL
    rectangles: expected 5, got 6 (+1)

=== summary: 7/8 pass ===
```

## When to run

- **After paragraph-filter changes** (Rules A through Q+) on `claude/friendly-mendel`
- **After tracer/template changes** on `claude/trace-fixes`
- **After rectangle-finder changes** on `claude/rectangle-fixes`
- **Before merging any of the above forward** to `claude/pipeline-generalize`

## When a sheet drifts

Each count has different sensitivity:

| Count | What changes it |
|---|---|
| `paragraphs` | OCR or paragraph-filter changes |
| `segments` | New seeds (template additions), tracer behavior |
| `nets` / `dots` | Tracer behavior, mapper changes |
| `buses` | Mapper / dense-zone detection |
| `rectangles` | Wire-mask coverage (more traces → fewer false rects) or detector tuning |

If only one count shifts and the others stay flat, the change is well-scoped.
If multiple shift, the new behavior cascaded through the pipeline — that's the
regression's value: catching unintentional ripples.

To re-baseline a sheet whose new counts are correct:
1. Edit `golden/<sheet>/counts.json` to the new values.
2. Add a checkpoint entry to `golden/NOTES.md` explaining what changed.
3. Commit with message like `Re-baseline <sheet> after <rule/feature>`.
4. Merge forward to `claude/pipeline-generalize` and propagate to siblings.

## Outputs are at one canonical location

`check_golden.py` writes to the **main repo**'s `extraction/` folder regardless
of which worktree it ran from:

```
/Users/josephgorenflo/Documents/traceagentmain/extraction/<sheet_id>/
├── all_templates_trace.png       — wire trace overlay
├── nets.png / nets.json          — mapped nets
├── segments.json / segments_enriched.json
├── <sheet>_rectangles.png / .json — scan detector output
├── <sheet>_merged_lines.{png,json}
└── <sheet>_scan_residual.png
```

Open these for visual inspection of any failing sheet.

## Reference docs (in every worktree)

- `REGRESSION_HANDOFF.md` — full workflow detail (this is the long-form companion)
- `TEXT_PROCESSING_HANDOFF.md` — text-processing-specific (friendly-mendel)
- `EXTRACTION_FOLDER_HANDOFF.md` — folder layout (gitignored vs tracked)
- `golden/NOTES.md` — running history of baseline shifts

## TL;DR for a new session

```
cd /Users/josephgorenflo/Documents/traceagentmain/.claude/worktrees/<your-branch>
python3 scripts/check_golden.py
```

That's the whole tool. If anything breaks or fails, open the relevant
visualization in `/Users/josephgorenflo/Documents/traceagentmain/extraction/`
and read `REGRESSION_HANDOFF.md` for the workflow.
