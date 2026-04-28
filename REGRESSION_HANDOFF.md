# Regression test + golden storage — instruction sheet

**Prepared on:** 2026-04-28
**Initial commit:** `01d8246` on `claude/pipeline-generalize`
**Latest:** `2a2f79b` (adds NOTES.md)
**Current target audience:** `claude/rectangle-fixes` chat

---

## TL;DR

7 sheets are committed as golden fixtures with expected counts. A
single command runs the full pipeline + tracer + mapper + rectangle
detector for each sheet and reports PASS/FAIL by count.

```bash
cd /Users/josephgorenflo/Documents/traceagentmain/.claude/worktrees/rectangle-fixes
python3 scripts/check_golden.py                  # all 7 sheets
python3 scripts/check_golden.py 11_sheet_4       # one sheet
python3 scripts/check_golden.py --skip-pipeline  # reuse existing CSVs (faster)
```

---

## Branch context

This regression infrastructure lives on three active branches, all
descended from `claude/pipeline-generalize`:

| Branch | Worktree | Purpose |
|---|---|---|
| `claude/pipeline-generalize` | `.claude/worktrees/pipeline-generalize` | Consolidation; merges from focused branches land here |
| `claude/trace-fixes` | `.claude/worktrees/trace-fixes` | Line-tracer evolution (find_center fix, dot-recursion in mapper) |
| `claude/rectangle-fixes` | `.claude/worktrees/rectangle-fixes` | **Where the rectangle-finder work lives** |

When the rectangle work is ready, the merge path is:

```
claude/rectangle-fixes  →  claude/pipeline-generalize  (consolidation)
```

---

## The 7 golden sheets

Listed in `golden/manifest.json`. Each entry has `pdf`, `page`, `note`.

| Sheet ID | Source | Note |
|---|---|---|
| `10_sheet_101` | `10.pdf` p1 | main-bus + CB1, original golden |
| `10_sheet_102` | `10.pdf` p2 | densest sheet (18 buses, 41 dots) |
| `10_sheet_103` | `10.pdf` p3 | balanced 3rd sheet of section 10 |
| `11_sheet_1`   | `11.pdf` p1 | XR-heavy with MSP / DBK / MOV families |
| `11_sheet_2`   | `11.pdf` p2 | dense, multiple MSP |
| `11_sheet_4`   | `11.pdf` p4 | Rule K case (-SS1 + CONTROLAB pin rows) |
| `11_sheet_5`   | `11.pdf` p5 | sparse / no buses (no-op regression) |

Selection covers section diversity, density range, family coverage,
and one known-edge-case-fixed-by-Rule-K sheet (11_sheet_4).

---

## Storage layout

**Per worktree (committed and code-related):**

```
worktree/
├── golden/                       (committed)
│   ├── manifest.json             7-sheet catalog
│   ├── NOTES.md                  drift / re-baseline notes
│   ├── 10_sheet_101/
│   │   └── counts.json           expected counts (only this is tracked)
│   ├── 10_sheet_102/
│   │   └── counts.json
│   ├── ... (5 more)
│   └── 11_sheet_5/
│       └── counts.json
├── scripts/
│   └── check_golden.py           regression runner
└── pipeline_500dpi/              (gitignored — pipeline + cropped PNGs + paragraph CSVs)
```

**Shared across all worktrees (single canonical location for outputs):**

```
/Users/josephgorenflo/Documents/traceagentmain/extraction/    ← MAIN REPO PATH
└── <sheet_id>/                                                  (gitignored)
    ├── all_templates_trace.png
    ├── nets.png
    ├── nets.json
    ├── segments.json
    ├── segments_enriched.json
    ├── <sheet_id>_rectangles.png
    ├── <sheet_id>_rectangles.json
    └── <sheet_id>_lines.png
```

**Key:** `check_golden.py` discovers the main repo via `git rev-parse
--git-common-dir` and writes to `MAIN_REPO/extraction/`, regardless of
which worktree it runs from. So you have **one** path to look at for
output, no matter which branch you're working on.

If you call `detect_components.py` / `trace/map_all_templates.py`
**directly** (not via check_golden.py), point `--outdir` at the
unified location:

```bash
python3 detect_components.py \
  --image pipeline_500dpi/<sheet>.png \
  --csv   pipeline_500dpi/<sheet>_paragraphs.csv \
  --outdir /Users/josephgorenflo/Documents/traceagentmain/extraction/<sheet>/
```

Otherwise outputs land in the worktree-local working directory and
become hard to find.

`.gitignore` rules in each worktree:

```
extraction_results/      # legacy, no longer used
extraction_sheet_*/      # legacy, no longer used
extraction/              # main-repo unified scratch (regeneratable)
pipeline_500dpi/         # pipeline scratch (per-worktree, branch-tied)
golden/*/*               # everything per-sheet…
!golden/*/counts.json    # …except the expected counts
!golden/manifest.json    # and the catalog
```

So when you commit, only `manifest.json`, per-sheet `counts.json`,
and `NOTES.md` make it into the repo. Working artifacts (segments,
nets, rectangles JSONs and the various PNGs) regenerate freely.

---

## What each `counts.json` looks like

```json
{
  "paragraphs": 70,
  "segments":   92,
  "nets":       65,
  "buses":      0,
  "dots":       3,
  "rectangles": 5
}
```

| Count | Source | Stability |
|---|---|---|
| `paragraphs` | OCR + friendly-mendel paragraph filter | stable |
| `segments` | trace_all_templates (per-seed wire trace) | stable |
| `nets` / `buses` / `dots` | mapper.py (segments → connected nets) | stable |
| `rectangles` | detect_components.py (Hough + pairing) | **noisy during rectangle-finder dev** |

If `paragraphs` changes, something shifted at the OCR / paragraph-filter
layer (`claude/friendly-mendel`). If `segments`/`nets` change, something
shifted in the tracer or mapper. If only `rectangles` changes, that's
the rectangle finder — re-baseline candidate when your work is done.

---

## Running the regression check

```bash
# Most thorough — full pipeline + tracer + mapper + rectangles for each sheet
python3 scripts/check_golden.py

# A single sheet (fast iteration during debugging)
python3 scripts/check_golden.py 11_sheet_4

# Skip the OCR pipeline step (uses cached CSVs in pipeline_500dpi/).
# Faster, no API cost, only meaningful if the CSVs are already current.
python3 scripts/check_golden.py --skip-pipeline
```

Output is per-sheet PASS / FAIL with a final summary:

```
[10_sheet_101] main-bus + CB1, original golden
  PASS  {'paragraphs': 169, 'segments': 125, 'nets': 70, ...}

[11_sheet_4] Rule K case (-SS1 + CONTROLAB pin rows)
  FAIL
    rectangles: expected 5, got 6 (+1)

=== summary: 6/7 pass ===
failed sheets: ['11_sheet_4']
```

Cost notes: a full run with `--skip-pipeline` is essentially free
(pure local compute, ~30 seconds across all 7 sheets). Without the
flag, each run re-OCRs each sheet via Google Vision (~7 API calls,
~$0.02, ~3-5 minutes total).

---

## The re-baseline workflow (for rectangle work)

When your rectangle finder lands and the new behavior is correct:

1. **Run the full check.** Confirm only `rectangles` failed; everything
   else PASSes. If anything other than rectangles changes, something
   non-rectangle leaked in — investigate before re-baselining.
2. **Update the affected `counts.json` files.** For each sheet that
   failed on rectangles only, edit `golden/<sheet>/counts.json` to
   the new value. (You can read the current count from the working
   artifacts in `extraction/<sheet>/<sheet>_rectangles.json`.)
3. **Commit and merge forward.** From `claude/rectangle-fixes`:

   ```bash
   git add golden/*/counts.json
   git commit -m "Re-baseline rectangles after finder tuning"
   ```

   Then merge into pipeline-generalize from its worktree:

   ```bash
   cd /Users/josephgorenflo/Documents/traceagentmain/.claude/worktrees/pipeline-generalize
   git merge claude/rectangle-fixes
   ```

4. **Re-run check on pipeline-generalize.** Should be 7/7 PASS.

---

## Currently drifting (as of this writing)

`11_sheet_4` rectangles: expected 5, current pipeline produces 6
(deterministic at 6 across runs). The 5 was captured during the
initial golden build but doesn't match the now-stable behavior.

When the rectangle finder is tuned, follow the re-baseline workflow
above. If your tuning intentionally produces different counts on the
other 6 sheets too, re-baseline all of them in the same commit.

See `golden/NOTES.md` for the latest drift state — it's updated as
sheets re-baseline.

---

## Adding a `--update-baseline` flag (optional)

A natural follow-up is a flag that re-baselines failing sheets in
one command:

```bash
python3 scripts/check_golden.py --update-baseline
# or per-sheet:
python3 scripts/check_golden.py 11_sheet_4 --update-baseline
```

Would write the actual counts into `golden/<sheet>/counts.json` for
any sheet whose actual differs from expected. ~10 lines added to
`scripts/check_golden.py`.

Not implemented yet. If the manual re-baseline workflow gets old
during rectangle iterations, this is the obvious next step.

---

## Files referenced

- `golden/manifest.json` — sheet catalog
- `golden/<sheet>/counts.json` × 7 — expected counts
- `golden/NOTES.md` — drift / re-baseline notes
- `scripts/check_golden.py` — regression runner
- `pipeline.py`, `trace/map_all_templates.py`, `detect_components.py` — invoked by the runner
- `.gitignore` — ignore rules for working artifacts

---

## Cross-reference

- `PIPELINE_GENERALIZE_HANDOFF.md` — pipeline-level generalization context
- `DEVICE_TEMPLATES_HANDOFF.md` — CB / MSP / DBK / MOV family templates
- `PARAGRAPH_MERGE_HANDOFF.md` — Rule K (lives on friendly-mendel)
