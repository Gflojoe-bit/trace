# Pass-2 branch seeding + rectangle gate — discovery & open work

Where this fits in the bigger picture: pass-2 already discovers wires that
primary trace seeds miss (busbar branches off isolated dots).  We explored
extending pass-2 to seed from EVERY perpendicular `branch` event a primary
trace records, not just `dot` events.  The idea works for some wires
(`24V DC` bus on sheet 15, `-X12` strip on sheet 15, `-X11` strip on sheet
14) but produces too many false positives without a rectangle-boundary
filter.

This doc captures what works, what doesn't, and exactly where to insert
the rectangle gate when the pipeline is restructured.

---

## Quick diagnostic — list the T-branch starts on any sheet

If you just want to SEE the data without reading code:

```bash
# All T-branch starts (singles + crossings)
python3 scripts/list_t_branch_starts.py 10_sheet_101

# Only single-branch T-junctions (what pass-2 would seed from)
python3 scripts/list_t_branch_starts.py 11_sheet_15 --singles-only

# Filter by position
python3 scripts/list_t_branch_starts.py 10_sheet_101 --near 981 1500
```

Reads `extraction/<sheet_id>/segments.json` (produced by
`trace/map_all_templates.py`).  Each row shows seed, position,
direction, step, number of real branches at that step, and number
of stub-discards at that step.  `kind=SINGLE` is a single-branch T
(pass-2 candidate); `kind=X2-way` is a 2+ way crossing.

Sheet 15 produces 11 single-branch T-junctions out of 31 total.
Sheet 101 produces 16 of 16.

## TL;DR — where the T-branch starts are recorded

Each "T-branch start" (the position where a perpendicular wire branches
off a trace's main path) is captured in **two places** by the tracer:

1. **`branches` list** — returned by `trace_slope()` in
   `trace/trace_from_seed.py`.  Each entry is `{x, y, dir, label}` where
   `(x, y)` is the perpendicular wire's center (already snapped via
   `find_center`) and `dir` is one of `'up' | 'down' | 'left' | 'right'`.
   Append site:
   ```
   trace/trace_from_seed.py:1303
       branches.append({
           'x': bcx, 'y': bcy, 'dir': arm_dir,
           'label': f'{label}->{arm_dir}',
       })
   ```
   Each primary trace result exposes this as `r['branches']` in
   `trace/trace_all_templates.py` (see `trace_one` return at line 275).

2. **`branch` events** — emitted into the trace's events list at the
   same step, carrying `dir` and `step`.  These are what you index on
   to figure out which branches were at the SAME dot (same step).
   Append site:
   ```
   trace/trace_from_seed.py:1307
       events.append({'type': 'branch', 'dir': arm_dir, 'step': step})
   ```

The two lists are appended in lockstep in the dot-handler loop — the
i-th `branch` event corresponds to the i-th entry in `branches`.

**Distinguishing real T-branches from stubs.**  As of commit `39fae34`,
`dot_arms_real` (a set local to `trace_slope`) tracks only branches
that passed the 100-px stub probe.  An arm whose perpendicular wire
is shorter than 100 px is emitted as a `branch_discarded` event and
does NOT enter `branches` or get a `branch` event.  So everything in
`branches` is already a "real" T-branch start, no further filtering
needed.

**Identifying a single-branch dot (vs. a 4-way crossing).**  Count
`branch` events per step in the events list:
```python
step_branch_count = {}
for ev in r['events']:
    if ev.get('type') == 'branch':
        step_branch_count[ev['step']] = step_branch_count.get(ev['step'], 0) + 1
```
A `dot` event at step S is a single-branch dot iff
`step_branch_count[S] == 1`.  Two or more = crossing.  Zero (no
`branch` at the dot's step) = a dot the trace passed through without
any perpendicular taking off (a stub or label-induced false dot).

---

## What's committed and working (commit `269058d`)

**Kink-junction dot** — when a vertical trace `T_terminate`s against a
horizontal busbar that extends `≥ 100 px` on BOTH sides (with a small
gap tolerance for the wire-column kink itself), emit a `dot` event
with `reason='kink_junction'` at the bus body row.  Pass-2 fires
perpendicular candidates from these dots, bypassing shared-row/col
suppression and the wire-extent short-check (since we already know
the bus is there).

Result: sheet 15 `24V DC` bus is now traced end-to-end via 3 kink dots
+ pass-2 walks between them.  Sheet 14 `-X11` strip same pattern
(captured by the earlier busbar walk-through commit `661c0e3`).

**PE `allow_dashed` gate on `single_branch_hollow_dot`** — PE traces
have `allow_dashed=True`, which accepts dashed-line branches without
the 100-px stub probe.  A dashed boundary line crossing a PE trace
was getting interpreted as a single-arm branch, then
`single_branch_hollow_dot` would corner the trace onto the dashed
rectangle boundary.  Sheet 101 `PE__2_down` was the trigger: 2
corners walking the perimeter of the Grounding Pad area.  Fix: skip
`single_branch_hollow_dot` when `allow_dashed=True`.  CB family
traces (the original use case for the corner mechanism) have
`allow_dashed=False` and continue to fire correctly.

## What we tried that didn't work — branch-seeded pass-2

The natural next step: when a primary trace records a `branch` event
(perpendicular arm peak at a dot, trace continues forward), pass-2
seeds a candidate at the branch position going in the branch
direction.  Implementation lives in `_trace_untraced_branches` in
`trace/trace_all_templates.py`:

```python
for r in primary_results:
    for b in r.get('branches', []):
        # seed at (b.x + DDX[b.dir]*12, b.y + DDY[b.dir]*12) going b.dir
```

Bypass shared-row/col suppression for these (the branch is at a known
wire junction by definition).  Coverage / extent / lasso still apply.

**Filters we added that helped but weren't enough:**
- Skip primaries with `allow_dashed=True` (PE traces) — their branches
  sit on dashed-line crossings, producing pass-2 trace candidates
  that walk dashed rectangle perimeters.
- Skip "crossing" dots (a dot with 2+ branches at the same step) —
  those are 4-way intersections, the perpendicular wires are
  typically already traced by other primary seeds.

**Why these aren't enough — false positives that remain:**

1. **CB-internal busbars.**  A 3-pole CB has horizontal busbar
   segments INSIDE the device body connecting the L1/L2/L3 phase
   pins.  When the CB top-side traces (`L1_top`, `L2_top`, `L3_top`)
   pass through these internal junctions, they record `branch`
   events.  Pass-2 then walks the internal busbar from one pin to
   the next.  Visible on sheet 101 as green segments walking
   horizontally through the `L1/L2/L3` labels and through the
   `CB =ON / =OFF` / `REMOTE TRIP BREAKER` / `REMOTE CLOSE BREAKER`
   terminal labels.

2. **Branches recorded at T_terminate.**  The dot handler in
   `trace_from_seed.py` records arm branches BEFORE the
   `T_terminate` check.  So a trace that ends as `T_terminate` still
   contributes branch entries.  Pass-2 then fires from a wire end,
   not from a true pass-through junction.

3. **Regression count.**  With branch-seeding enabled, sheets that
   used to PASS in golden checks now fail with `segments +12,
   nets +3, rects -1` (sheet 10/101 was net-positive but the
   `rects -1` indicates the new traces ate into the rectangle
   detector's mask).  Other sheets see similar 3-10 segment additions
   from internal-busbar walks.

## The fix: rectangle gate

User's intuition: **a pass-2 candidate that would cross or stay inside
a rectangle (device body) is internal — reject it.**

Rectangles already exist via `detect_rectangles_scan.py`.  Today the
pipeline order is:

```
trace_all_templates.py  →  detect_rectangles_scan.py
```

`detect_rectangles_scan.py` reads `segments.json` (so it has primary
trace coverage to mask out wire pixels and isolate rectangle outlines).
We can't simply call it before pass-2 because it depends on segment
output.

**Two viable restructurings:**

### A) Two-phase pass-2 inside the same trace driver

Inside `trace_all_templates.py`:
1. Run primary traces.
2. Write a preliminary `segments.json` containing primary results only.
3. Invoke `detect_rectangles_scan.py` (subprocess or imported) on the
   preliminary segments.
4. Read the rectangle JSON back, then run pass-2 with rectangle
   filtering enabled.
5. Write final `segments.json` (primary + pass-2).

Pros: localized to the trace driver; no pipeline changes.
Cons: detect_rectangles runs twice (once before pass-2, again after
because `map_all_templates.py` invokes it as the next stage).

### B) Pipeline restructure — make pass-2 its own stage

Move pass-2 out of `trace_all_templates.py` into a separate stage that
runs AFTER `detect_rectangles_scan.py`.  Pipeline becomes:

```
primary traces  →  detect_rectangles_scan.py  →  pass-2 (rect-aware)  →  mapper
```

Pros: clean separation of concerns; rectangles available naturally.
Cons: bigger refactor of `map_all_templates.py` and the regression
runner `scripts/check_golden.py`.

## Where to insert the rectangle check

Inside `_trace_untraced_branches` (or its successor), after each pass-2
candidate (sx, sy, sdir) is generated and BEFORE adding it to the
candidates list, run:

```python
def _crosses_rectangle(sx, sy, sdir, rectangles, walk_ahead=200):
    """Project the candidate trace forward by walk_ahead and check if
    its path would enter the interior of any rectangle.  Reject if so.
    """
    dx, dy = DDX[sdir], DDY[sdir]
    for d in range(1, walk_ahead + 1):
        x, y = sx + dx*d, sy + dy*d
        for rect in rectangles:
            if rect['x'] <= x <= rect['x'] + rect['w'] and \
               rect['y'] <= y <= rect['y'] + rect['h']:
                # Edge of rectangle is fine (wires terminate at edges),
                # but the INTERIOR is a device body.  Use a margin to
                # allow wire-on-edge.
                margin = 5
                if (rect['x'] + margin <= x <= rect['x'] + rect['w'] - margin
                        and rect['y'] + margin <= y <= rect['y'] + rect['h'] - margin):
                    return True
    return False
```

Apply same check at the dot-based loop too — current kink-junction
candidates also benefit from this gate (won't false-fire on a hollow
ring INSIDE a device body, e.g.).

## What to revert if you want a clean slate

If you start from `269058d` and re-do this with the rectangle gate
from the start, drop these unstaged changes in `trace_all_templates.py`:

- `branch_seeds` counter and the `for r in primary_results / for b in
  r.get('branches', [])` block inside `_trace_untraced_branches`
- The `allow_dashed` field in the `trace_one` return dict (and
  matching field in the `out_of_bounds` early-return)
- The 4th counter (`skipped_crossing`) in the pass-2 stats print

The kink_junction code in `trace_from_seed.py` should stay — that's
the part of this work that's earning its keep.

## Specific call sites for the generalized session

| File | Where | What |
|---|---|---|
| `trace/trace_all_templates.py` | `_trace_untraced_branches` (line ~72) | Add `rectangles=None` parameter, apply rect gate at candidate-generation |
| `trace/trace_all_templates.py` | line ~667 (call to `_trace_untraced_branches`) | After option A: invoke rect detection between primary + pass-2 |
| `scripts/check_golden.py` | line ~80 | If pipeline restructured (option B), the regression runner needs to call the new pass-2 stage |
| `detect_rectangles_scan.py` | — | Already produces the right output, just needs to be called earlier in the chain |

## What to bring to the generalized session

- This doc
- Sheet 10/101 v3 trace image at `~/Desktop/noell/annotations/10_sheet_101_trace_reverseT_v3.png`
  (shows the false-positive walks through CB labels)
- Sheet 15 v2 trace image at `~/Desktop/noell/annotations/11_sheet_15_trace_kink_v2.png`
  (shows the working kink-junction case — what we want to preserve)
- Last good regression numbers (commit `269058d`, the kink-junction +
  PE-gate commit): 3/13 PASS, sheet 101 nets drift was reduced from
  -8 to -1
