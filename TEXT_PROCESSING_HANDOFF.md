# Text-processing branch — regression workflow

**Branch:** `claude/friendly-mendel`
**Worktree:** `/Users/josephgorenflo/Documents/traceagentmain/.claude/worktrees/friendly-mendel`
**Owner of:** `trace/paragraph_filter.py` (Rules A through O), `trace/google_ocr.py`, OCR + paragraph-merge logic.

---

## When to run the regression

After **any** change to `trace/paragraph_filter.py` (or `trace/google_ocr.py`), run the
regression check before declaring the rule ready to merge forward.

The regression is **8 sheets** spanning section 10 (the original golden) and section 11
(Rule K / motor-pin / SS1 cases). It captures the full ripple of a paragraph-filter
change: OCR → paragraph filter → CSV → tracer → mapper → scan detector. A new rule
that splits one paragraph correctly may also shift segment / net / dot counts
because more split labels generate more terminal seeds.

That ripple **is the regression's value** — it tells you whether the rule's
downstream effects are what you intended.

---

## How to run

```bash
cd /Users/josephgorenflo/Documents/traceagentmain/.claude/worktrees/friendly-mendel
scripts/check_text.sh                    # all 8 sheets
scripts/check_text.sh 11_sheet_4         # one sheet
```

The wrapper:
- Runs the **full** pipeline with `--all` (catalog + schematic + filter) for every
  sheet. `--skip-pipeline` is explicitly blocked because it would reuse cached CSVs
  from a previous filter version and report "no change."
- Reads PDFs from the main repo's hydrated copy via `MAIN_REPO/<pdf>`, so this
  worktree's LFS state doesn't matter — works even if `schematics/electrical/*.pdf`
  here are unhydrated 131-byte LFS stubs.
- Forwards all other args to `scripts/check_golden.py`.
- Cost: ~$0.06 per run (8 sheets × 3 OCR calls — RED-zone box_a + box_b + GREEN-zone
  schematic). Wall time: ~3-5 minutes.

Output is per-sheet PASS/FAIL with a final summary, same as `check_golden.py`.

**No first-time setup is needed.** No `git lfs pull` required, no manual catalog
bootstrap — `check_text.sh` handles both automatically by pointing at the main
repo's hydrated PDFs and running catalog before schematic.

---

## Reading the output for text-rule changes

Each sheet reports six counts:

| Count | What a paragraph-filter change does to it |
|---|---|
| `paragraphs` | **Direct signal.** A split/glue rule changes this immediately. |
| `segments` | Indirect — more split labels → more terminal seeds → more traces. |
| `nets` | Indirect — new traces may merge into existing nets or form new ones. |
| `buses` | Mostly stable. A new rule rarely affects bus detection. |
| `dots` | Indirect — same path as `nets`. |
| `rectangles` | Mostly stable, except when the rule unmasks a label that was hiding a wire. |

If only `paragraphs` shifts and the others stay flat, you're catching pure OCR-noise
correction with no downstream effect. If `paragraphs` and the trace counts both
shift, the new rule is unblocking real seeds — that's the case where you most
need the regression to confirm intentional behavior.

---

## When the new counts are correct (re-baseline workflow)

If the shifts are intended (e.g., Rule K / motor-pin re-baselines we did earlier):

1. From this worktree:
   ```bash
   scripts/check_text.sh                 # confirm only the expected sheets fail
   ```
2. For each sheet whose new counts are correct, edit `golden/<sheet>/counts.json`
   to match the actual values produced by the run. Working artifacts in
   `/Users/josephgorenflo/Documents/traceagentmain/extraction/<sheet>/` are the
   source of truth (segments.json, nets.json, `<sheet>_rectangles.json`).
3. Add a checkpoint section to `golden/NOTES.md` describing what the new rule
   does and why each shifted sheet is a legitimate baseline change (not a
   regression).
4. Commit:
   ```bash
   git add trace/paragraph_filter.py golden/ NOTES.md
   git commit -m "Add Rule X — <one-liner>; re-baseline N sheets"
   ```
5. Tell the cross-branch coordinator chat to merge forward to
   `claude/pipeline-generalize` and propagate.

---

## When the new counts are wrong (debug workflow)

If a shift looks unintentional (e.g., a sheet's `paragraphs` dropped by 5 when
the new rule shouldn't have touched anything):

1. Open the affected sheet's CSV at
   `pipeline_500dpi/<sheet>_paragraphs.csv`. Sort by `text_nospace` and find
   what changed vs. expectation.
2. Cross-reference the schematic JSON at
   `pipeline_500dpi/<pdf-stem>_page_<N>_schematic.json`'s `paragraphs[]` field
   to see word-level OCR detections — confirm whether your rule fired where it
   shouldn't, or didn't fire where it should.
3. Refine the rule, re-run `scripts/check_text.sh <sheet_id>` (single sheet
   for fast iteration), repeat until counts are right.
4. Then run the full check before merging.

---

## Reference

- `REGRESSION_HANDOFF.md` — generic regression-test docs (workflow, paths)
- `EXTRACTION_FOLDER_HANDOFF.md` — extraction folder layout
- `golden/NOTES.md` — checkpoint history (Rules K/L/M/N + scan-detector switchover)
- `golden/manifest.json` — the 8-sheet catalog
- `scripts/check_golden.py` — the underlying regression runner
- `scripts/check_text.sh` — this branch's text-processing wrapper
