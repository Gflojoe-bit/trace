# Line tracer — handoff to a new chat

**Branch:** `claude/quizzical-jang` at HEAD `7fd235b` (as of this doc).
All work committed. Zero uncommitted changes on tracked files.

**Run command:** `python3 trace/trace_all_templates.py` from worktree root.
Produces `pipeline_500dpi/all_templates_trace.png` (wires + events) and
`pipeline_500dpi/all_templates_overlay.png` (template seeds only).

---

## Quick architecture map

All production code in `trace/`. External input: `pipeline_500dpi/`
(symlinked from the repo root; output of the `friendly-mendel` text-merge
pipeline — clean cropped PNG + paragraphs CSV per sheet).

```
trace/
  crosshair_tracer.py   — sensor primitives (tip, dot_fill, is_real_dot,
                          circle_fill, find_center, probe_path)
  trace_from_seed.py    — main trace_slope() walker with ALL pass-through
                          rules (fuse, knife switch), sensors, commit
                          logic, drift-watch, coil filter, etc.
  templates.py          — all 8 symbol templates + OCR anchor loading +
                          resolver functions + shared-row detection
  trace_all_templates.py — runs every template against every anchor on
                          a sheet, produces combined trace image
  render_all_templates.py — produces overlay image (seeds only, no trace)
  trace_cb_seeds.py     — legacy CB-only runner, still works
```

---

## 8 templates, what they match, and sheet-101 counts

| kind | regex | sheet-101 instances | seeds each |
|---|---|---|---|
| `CB` | `-CB1` exact | 1 | 6 (L1/L2/L3 top+bot) |
| `PB` | `-PB*` prefix | 1 | 3 (top/right/bottom) |
| `XREF` | `^[=/]\d` | 18 | 2 (sides) bbox-relative |
| `TERMINAL` | digits / letter+digit | 20 | 2–4 (shared-row suppresses l/r) |
| `PE` | `^PE$` | 7 | 2–4 (dot-anchored or wire-snapped) |
| `PE_BUSBAR` | `^PE-busbar$` | 2 | 4 (dot-offset +96,+27 from label) |
| `PE_WIRE_LABEL` | ends in PE, not exactly PE/PE-busbar | 3 | 2 (along label orientation axis) |
| `CT` | `^-CT\d$` | 3 | 2 (k and l secondary wires) |

**Total:** 55 template instances on sheet 101, ~150 seeds.

---

## Notable tracer features (all in `trace_from_seed.py`)

- **Locked sensors** — `locked_scan`, `locked_arm`. Gap-aware: only count
  dark pixels *connected* to the center. Avoids leaking across wire gaps.
- **Slope lock** — first 20 steps calibrate wire slope, then march.
- **Dot detection** — 97% fill + 26px quadrant check (`ch.is_real_dot`).
- **Cable label detection** — short symmetric width bump, no arms.
- **Blade detection** — bump with no arms + post-bump dark-center drift.
- **Coil filter** — 2+ width bumps in 60 steps → suppress blade for 200
  steps (kills false-fires inside CT coils).
- **Fuse pass-through** — `detect_fuse_body`: two symmetric narrow vertical
  outline clusters → plow forward through the fuse body.
- **Knife-switch pass-through (NEW)** — `detect_knife_switch`: after a
  blade event, look for a 20-80 px gap with wire resumption. If found,
  enter `in_switch` mode, cross the gap, continue tracing. This is why
  CB top seeds now T_terminate at the power rail instead of stopping at
  the FDS1 blade.
- **drift_watch off-wire timeout** — fixed an early bug where drift_watch
  would gate off forward-commit forever when the trace walked across
  empty space.
- **allow_dashed=True** (per-seed flag) — raises gap tolerance and skips
  probe_path stub check for PE traces.
- **short_arm=True** (per-seed flag) — additional 3-10 px perpendicular
  arm sensor for CT traces whose corner wire is closer than the 14-px
  long-arm dead zone.
- **Peak-arm tracking (short_arm only)** — arm peaks remembered across
  the walk, not just while committed, so corners can be detected even
  if arms fired pre-commit. Corner re-seed pivots from the peak
  position, not the current position.

---

## Shared-row boundary suppression

`find_shared_row_ys` groups terminal-style (TERM + PE) anchors by cy
within ±5 px. Any row with ≥3 anchors is treated as a boundary/bus row —
the terminals on that row only emit up/down seeds, never left/right.
Prevents traces riding the horizontal boundary through every terminal
mounted on it.

Sheet 101 detected boundary rows: y≈756 (V1/V2/V3), y≈1380 (4 PEs),
y≈1479 (14 terminals — the "big row").

---

## Key events the tracer records

- `corner`, `T_terminate`, `stub_end`, `dead_end`, `diagonal`, `boundary`
- `dot`, `label`, `blade`
- `branch`, `branch_discarded`
- `fuse_enter`, `fuse_exit`, `fuse_giveup`
- `switch_enter`, `switch_exit` (NEW)
- `out_of_bounds`, `stall`

Events are per-seed. Trace continues through fuses / switches; stops at
corners that lead to dead-ends, blades without resume patterns, T-junctions.

---

## Recent trajectory of work (last ~15 commits)

```
7fd235b  PE_WIRE_LABEL: wire axis from label orientation, not scan dir
6aebd45  Add PE_WIRE_LABEL template — wire-side labels ending in PE
0ab075d  Knife-switch pass-through: trace continues past blade detections
3a4f660  Add INSTRUCTIONS_FOR_RECTANGLE_BRANCH.md
(archive)  Archive legacy surface scripts
79e45db  Add CT template — detects CT secondary wires and seeds both
d6d489c  CT traces now detect close-range corners via short_arm flag
a1d1e55  Split PE-busbar into its own template with dot-offset seeds
2a2d8e3  Add PE template — PE and PE-busbar ground anchors
de57133  PE traces dashed ground wires via allow_dashed flag
fc54b28  Add TERMINAL template + fix drift_watch off-wire timeout bug
408d3c3  Add XREF template — bbox-relative seeds for cross-references
6a79eac  Add templates.py — OCR-anchored CB and PB symbol templates
60823c3  Replace trace_from_seed.py with locked-sensor implementation
63c93ff  Add locked-sensor tracer with fuse pass-through
```

---

## Open threads / known issues

1. **`IPE` OCR artifact** — on sheet 101, `IPE` is really `1PE` (the `1`
   glyph read as `I`). User said "deal with later". Rule C fuzz correction
   would need to add `1PE` pattern or handle it downstream.

2. **PB1_right → diagonal** — PB1's dashed ground wire to the right
   hasn't been followed. Would need `allow_dashed=True` on PB templates
   to match how PE does it. Left alone per user preference.

3. **PE traces on sheet 101 still mostly dead_end** — dashed gaps are
   sometimes larger than `DASHED_FWD_LOOKAHEAD=130`. Tune-up candidate.

4. **CT3_up dead_end while CT1/CT2 T_terminate** — CT3's wire path genuinely
   ends at an asymmetric location; not a bug.

5. **Rectangle detection NOT YET BUILT** — see
   `INSTRUCTIONS_FOR_RECTANGLE_BRANCH.md`. Next milestone; should be its
   own worktree off `claude/quizzical-jang` (new branch
   `claude/rectangles`).

---

## If you pick this up in a new chat

Most efficient boot:

1. `cd /Users/josephgorenflo/Documents/traceagentmain/.claude/worktrees/quizzical-jang`
2. `git log --oneline -10` to see recent work
3. Read this doc + `INSTRUCTIONS_FOR_RECTANGLE_BRANCH.md` if doing rectangles
4. `python3 trace/trace_all_templates.py` to see current output
5. Open the two generated PNGs to eyeball trace quality

If the user says "continue the tracer work":
- Commit state is clean, no need to replay anything
- They'll usually send an annotation image to the annotation folder
  (`~/Desktop/noell/annotations/`) showing what needs detection
- Extract annotations via color masks (red rect, blue dot, green dot, cyan)
- See existing templates for the pattern (regex + resolver + plumb into
  get_all_seeds, trace_all_templates, render_all_templates)

If they say "something looks wrong":
- Always diagnose with pixel data FIRST (`binary[y, x]` slices) before
  proposing fixes
- The user often sends an annotated crop pointing at a specific problem;
  extract the marker coords programmatically then probe the pixels

Memory notes on working style:
- **No image printing to chat** (user has called this out; see the
  feedback_approach.md memory file)
- **Save renders to both `pipeline_500dpi/` and sometimes to
  `extraction_results_500dpi/`** on the main repo
- **Describe features by position, not by name** when debugging
- **Short iterative diffs** — the user prefers small commits over big rewrites

---

## Production file layout (what NOT to mess with)

```
trace/                       — production, working, tested
archive/surface_scripts/     — old CLIs, reference-only
pipeline_500dpi/             — symlink to text-merge branch output
extraction_results/          — output mirror
```

Root-level `.py` still has old rectangle-detection scripts
(`detect_rectangles.py`, `detect_component_boxes.py`, etc.). Leave alone
until rectangle detection is built — then archive.
