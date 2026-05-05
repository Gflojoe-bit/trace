# `check_golden.py` — PDF path resolves to LFS pointer in non-main worktrees

**Status:** ✅ **RESOLVED** on `claude/pipeline-generalize` (and propagated).
The fix proposed below was applied verbatim — `MAIN_REPO / pdf` instead of
`REPO / pdf` — plus a complementary `--all` flag change so `check_golden`
also bootstraps the registry's `sheet_number` entries on fresh worktrees.
Verified working on `claude/friendly-mendel`. Kept in repo as historical
record of the diagnosis.

---

**Reported from:** `claude/friendly-mendel`
**Script in question:** `scripts/check_golden.py` (also wrapped by `scripts/check_text.sh`)
**Date:** 2026-05-05

---

## TL;DR

When `check_golden.py` runs from any worktree other than the main repo
(which is most of them), it tries to open the PDF at the worktree's
local path. The PDFs are Git LFS-tracked and the worktree only has
**131-byte LFS pointer files**, not actual PDFs. PyMuPDF then errors:

```
pymupdf.mupdf.FzErrorFormat: code=7: no objects found
```

…and **every sheet fails before any pipeline / tracer / rectangle
work runs**. Result: `0/8 pass`, but the failure is at the I/O layer,
not in any branch's code under test.

---

## Reproduce

```bash
cd /Users/josephgorenflo/Documents/traceagentmain/.claude/worktrees/friendly-mendel
scripts/check_text.sh
```

Output excerpt:

```
[10_sheet_101] main-bus + CB1, original golden
    FAILED: ... pipeline.py .../friendly-mendel/schematics/electrical/10.pdf ...
    stderr: ... pymupdf.mupdf.FzErrorFormat: code=7: no objects found
  FAIL  could not regenerate
[…repeats for every sheet…]
=== summary: 0/8 pass ===
```

Verifying the LFS pointer:

```
$ file schematics/electrical/10.pdf
schematics/electrical/10.pdf: ASCII text                  ← pointer, not a PDF

$ file /Users/josephgorenflo/Documents/traceagentmain/schematics/electrical/10.pdf
…/10.pdf: PDF document, version 1.2, 3 pages              ← real PDF in main repo
```

---

## Root cause

`check_golden.py` already discovers the main-repo path via git:

```python
# scripts/check_golden.py
REPO       = Path(__file__).resolve().parent.parent     # worktree root
MAIN_REPO  = _main_repo()                                # main repo (where real PDFs live)
SCRATCH    = MAIN_REPO / 'extraction'                    # ← uses MAIN_REPO correctly
```

But when it calls the pipeline it uses **`REPO`** for the PDF path:

```python
rc = run([
    sys.executable, str(PIPELINE_PY),
    str(REPO / pdf),                       # ← wrong, this is the LFS pointer
    '--schematic', '--filter',
    '--page', str(page),
    ...
], cwd=REPO)
```

The manifest entries are relative paths like `schematics/electrical/10.pdf`,
which exist in both the worktree (as LFS pointers) and the main repo (as
real PDFs). The script picks the worktree copy.

---

## Suggested one-line fix

```diff
     rc = run([
         sys.executable, str(PIPELINE_PY),
-        str(REPO / pdf),
+        str(MAIN_REPO / pdf),
         '--schematic', '--filter',
         '--page', str(page),
         '--dpi', '500',
         '--output', str(SCRATCH_PIPELINE),
         '--knowledge', str(REPO / 'trace_knowledge.json'),
     ], cwd=REPO)
```

`MAIN_REPO` is already computed by `_main_repo()` via
`git rev-parse --git-common-dir`, so the change is self-contained.
`trace_knowledge.json` is **not** LFS-tracked and exists fully in the
worktree, so its `REPO / ...` resolution stays correct.

---

## Why this is safe

* `MAIN_REPO` is the same path regardless of which worktree the
  script runs in (single canonical location for shared assets).
* The main repo always has the real LFS-pulled PDFs after a fresh
  `git lfs pull`.
* When `check_golden.py` runs from the main repo itself,
  `MAIN_REPO == REPO`, so behavior is unchanged.
* No change to the manifest, no change to any sheet ID, no change to
  any expected counts.

---

## Verifying after the fix

From any worktree (e.g. `claude/friendly-mendel`):

```bash
cd /Users/josephgorenflo/Documents/traceagentmain/.claude/worktrees/friendly-mendel
scripts/check_text.sh
```

Expected: pipeline now opens the real PDFs, runs OCR (~$0.05–0.15 in
API spend), traces and rectangles produce output, and the summary
reports counts vs. golden. Whether 8/8 PASS or some sheets drift
becomes the actual signal about the branch's paragraph-filter state.

---

## Notes for the owning branch

* The fix belongs on whichever branch is the source of truth for
  `scripts/check_golden.py` — likely `claude/rectangle-fixes` or
  `claude/pipeline-generalize` since `REGRESSION_HANDOFF.md` was
  initially written from `pipeline-generalize`.
* Once the fix lands there, normal merge-forward into other worktrees
  (friendly-mendel, trace-fixes, etc.) picks it up.
* No regression risk — the change only affects the PDF path the
  pipeline subprocess receives.

---

## Until the fix lands

Two interim options on `claude/friendly-mendel` (or any non-main
worktree):

1. **`git lfs pull` inside the worktree** — replaces the 131-byte
   pointers with real PDFs. Doubles disk usage per worktree but
   `check_text.sh` works as-is. Probably overkill for short-term use.

2. **Run pipeline manually with absolute MAIN_REPO PDF path**, then
   call `check_golden.py --skip-pipeline` to use the cached CSVs.
   `check_text.sh` rejects `--skip-pipeline`, so call
   `scripts/check_golden.py` directly:

   ```bash
   python3 pipeline.py \
       /Users/josephgorenflo/Documents/traceagentmain/schematics/electrical/10.pdf \
       --schematic --filter --page 1 --dpi 500 \
       --output pipeline_500dpi --knowledge trace_knowledge.json
   # repeat for each (pdf, page) in golden/manifest.json …
   python3 scripts/check_golden.py --skip-pipeline
   ```

Both are workarounds; the one-line fix in `check_golden.py` removes
the need.
