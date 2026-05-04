# Mapping system — handoff to a new chat / branch

**Prepared on:** 2026-04-21
**Tracer state at hand-off:** `claude/quizzical-jang` @ `8de8c29`
**Text-merge state at hand-off:** `claude/friendly-mendel` @ `fd199b1`
**Target branch to build on:** `claude/mapping` (not yet created)

---

## Part 1 — What exists today (the tracer + text-merge stack)

### Text-merge branch `claude/friendly-mendel` @ `fd199b1`

Google Vision OCR → filtered paragraphs CSV + clean cropped PNG, per sheet.

Per-sheet outputs at `pipeline_500dpi/`:
```
10_sheet_NNN.png              ← clean crop, 5183x3342, 500 DPI
10_sheet_NNN_paragraphs.csv   ← filtered paragraphs
10_sheet_NNN_annotated.png    ← boxes drawn
10_page_N_schematic.json      ← raw + filtered data
```

CSV header:
```
section, sheet, page, origin_idx, sub_idx, rule, text_nospace, text_joined,
word_count, orientation, x, y, width, height, center_x, center_y, tight,
fuzz_corrected
```

**Split rules A / B / F / G / H + fuzz-correct C**, applied *recursively*:
- **A**: paragraph contains 2+ `=` → split on each `=`
- **B**: starts with `=<section>/<digits>` and has tail → split [cross-ref] + [tail]. Tightened to skip `=<section>+<location>` compounds like `=11+E3-CBB1:11`.
- **C**: fuzz correct single-char OCR errors (`VZ→V2`, `LZ→L2`, `PO→PE`, etc.) with confusion-pair tiebreaker.
- **F**: pure-integer sequence with glyph-gap >50 px → split at gaps (`15161718` → 4 tokens).
- **G**: cross-ref decimal tail exceeds `=XX/YY[.x][.x]` format → split illegal extension.
- **H**: wire-label glued to sheet cross-ref (`Q1:2/101.5` → `Q1:2` + `/101.5`). Only fires on non-`=` paragraphs.

Rules apply recursively: after Rule A splits a glued paragraph, Rule G can re-fire on each sub-group. Previously single-pass, which left invalid `=11/2.20` stragglers.

Current counts:

| Sheet | Words | Filtered | Rule counts (A/B/F/G/H) |
|-------|-------|----------|--------------------------|
| 101   | 361   | 169      | 6 / 4 / 6 / 0 / 0        |
| 102   | 677   | 212      | 19 / 6 / 0 / 48 / 6      |
| 103   | 313   | 106      | 6 / 4 / 0 / 4 / 0        |

Known OCR gaps that the filter can't fix: missing `L1` on bus bar, missing `L` / `l` on CT secondaries, `Kk` returned as single token on CT primaries. Tracer must handle these via templates + landmarks.

Rerun:
```bash
cd .claude/worktrees/friendly-mendel
python3 pipeline.py /Users/josephgorenflo/Documents/traceagentmain/schematics/electrical/10.pdf \
    --schematic --dpi 500 --filter --annotate \
    --output /Users/josephgorenflo/Documents/traceagentmain/pipeline_500dpi \
    --knowledge trace_knowledge.json
```
Note: the PDF lives in the main repo, not in LFS-pointer form. Use the absolute path.

### Tracer branch `claude/quizzical-jang` @ `8de8c29`

8 templates matching OCR anchors to wire seeds. Each template resolves its anchors into seed positions + directions, then `trace_slope` walks each seed along the wire using locked (gap-aware) sensors.

```
trace/
  crosshair_tracer.py   — sensor primitives (locked_scan, locked_arm,
                          detect_fuse_body, is_real_dot, find_center,
                          probe_path)
  trace_from_seed.py    — trace_slope walker + ALL pass-through rules
                          (fuse, knife switch, diagonal-follow)
  templates.py          — all 8 symbol templates + OCR anchor loader +
                          resolvers + shared-row detection + helpers
  trace_all_templates.py — runs every template against every anchor on
                          a sheet, produces combined trace image
  render_all_templates.py — produces overlay image (seeds only, no trace)
```

**8 templates** (regex / kind / approx count on sheet 102):

| Kind | Regex | Seeds per anchor |
|---|---|---|
| CB | `-CB1` exact | 6 (L1/L2/L3 top+bot) |
| PB | `-PB*` prefix | 3 (top/right/bottom) |
| XREF | `^[=/]\d` | 2 (sides, wire-snapped with circle step-through) |
| TERMINAL | digits / letter+digit | 2–4 (shared-row suppresses l/r) |
| PE | `^PE$` | 2–4 (dot-anchored or wire-snapped; shared-row suppresses l/r) |
| PE_BUSBAR | `^PE-busbar$` | 4 (dot-offset) |
| PE_WIRE_LABEL | ends in PE, not exactly PE/PE-busbar | 2 (horizontal labels suppressed on shared rows) |
| CT | `^-CT\d$` | 2 (k and l secondary wires) |

**Template helpers in `templates.py`:**
- `find_shared_row_ys(anchors)` — groups terminal-style anchors by cy; ≥3 at same cy = shared row (terminal strip / bus).
- `_find_continuous_dark_line(binary, axis, scan, span, min_run)` — used by PE_WIRE_LABEL, XREF to snap seeds onto the wire column, not bbox center.
- `_walk_to_clean_seed(binary, wire_x, start_y, direction, clear_half_width=15)` — walks along wire until ±15 px is clean. Used by XREF to step past hollow circles and neighbor-label letters.

**Tracer features in `trace_from_seed.py`:**
- Slope lock from first 20 steps
- Locked sensors (gap-aware — only counts connected pixels)
- Dot detection (97% fill + quadrant check)
- Cable label + blade + coil filter
- Fuse pass-through
- Knife-switch pass-through (blade event → 20-80 px gap → resume)
- **Diagonal-follow rescue before dead_end** (NEW this session) — fits slanted samples, walks fitted slope, terminates at horizontal/vertical bus
- `allow_dashed` (per-seed flag) — raises gap tolerance for PE traces
- `short_arm` (per-seed flag) — tighter corner detection for CT

**Event types emitted:**
`corner`, `T_terminate`, `stub_end`, `dead_end`, `diagonal`, `boundary`, `dot`, `label`, `blade`, `branch`, `branch_discarded`, `fuse_enter`, `fuse_exit`, `fuse_giveup`, `switch_enter`, `switch_exit`, `diagonal_follow` (NEW), `out_of_bounds`, `stall`.

### Outputs from this session

```
extraction_sheet_101/all_templates_trace.png
extraction_sheet_102/all_templates_trace.png
extraction_sheet_103/all_templates_trace.png
```

Sheet 102 seed totals after latest fixes:
- CB 6, PE 8, PE-busbar 4, PE-wire-label 2, TERM 66, XREF 142
- 228 seeds total, 413+ total segments traced

Sheet 101 regression: zero seed-count changes, small increases in traced segment length (PE 18→19, TERM 66→68).

---

## Part 2 — This session's work (3 commits on quizzical-jang)

### `33ce45b` — PE_WIRE_LABEL: shared-row suppression + bbox-aspect-ratio orientation override

**Problem:** Two OCR quirks caused PE-suffix wire labels to ride horizontal buses across wide portions of sheet 102.

1. `IPE` on sheet 102 is really `1PE` concatenated by Google Vision. Its 48×27 bbox sits on terminal-strip shared row y≈1412. Template seeded left/right along the rail, riding every terminal on it.
2. `-Q1:PE` on sheet 102 has 51×101 bbox (clearly vertical, 2:1 tall) but OCR returned `orient='horizontal'`. Template trusted `orient`, picked horizontal wire axis, found TR1 top bus at y=291, rode it 3698 px.

**Fix** in `resolve_pe_wire_label_template()`:
- If label is horizontal AND bbox overlaps any shared row → emit no seeds. The real PE terminal on the strip is handled by PE_TEMPLATE.
- Override OCR `orient` when bbox aspect ratio disagrees: `h >= w * 1.3` → treat as vertical.

### `36e5237` — XREF: wire-snap seed placement with hollow-circle step-through

**Problem:** On BUS 1 (sheet 102) the 12 cross-ref labels (`=11/1.2`, `=11/1.3`) sit in tight bundles with overlapping neighbor-label bboxes (`01L1.2`, `0-6`, `=11+E3-CBB1:11`) and hollow terminal circles just above each bbox. Original XREF template seeded at bbox center, landing inside circle rims or next to letter strokes → false corner → dead_end after 4-17 px.

**Fix** in `resolve_xref_template()`:
1. Scan **above** the bbox (for top seed) and **below** (for bottom seed) using `_find_continuous_dark_line` to find the true wire column.
2. Walk along that column using `_walk_to_clean_seed` until ±15 px around the wire is clean — no circle rim, no neighbor letter strokes. ±15 matches `find_center`'s scan radius so re-centering doesn't drift.

**Result on BUS 1:** trace length 4-17 px → 267-449 px.

### `8de8c29` — Diagonal-follow rescue before dead_end on slanted wire tails

**Problem:** Wires meet busbars via short slanted legs (vertical wire → 20-40 px of ~30° diagonal → horizontal bus). `locked_scan` is axis-aligned, so the slanted portion drops forward darkness and the trace dead_ends 20-40 px short of the bus.

**Fix** in `trace_from_seed.py`:
New `follow_diagonal()` called before both dead_end sites.
1. Sample up to 60 rows/cols forward, recording nearest dark cluster at each step.
2. Incremental line fit. After 10 accepted samples, reject any new sample more than 3 px off the running fit — truncates at the bus's horizontal line so it doesn't pollute the slope.
3. Require |slope| in [0.3, 3.0] and residuals ≤ 2.5 px.
4. Walk the fitted slope; pull actual nearest dark cluster at each step.
5. Stop when a 40+ px continuous bar is found → `T_terminate`; wire runs out → `dead_end`; 120 steps → `diagonal`.

**Result on BUS 1 (12 wires):** 9 T_terminate cleanly at the bus, 3 correctly trace *further* via real corners to CB1 panel terminals (not a bug — those 3 have actual phase-wire connections going up).

**Regression-safe:** only activates as a rescue from existing dead_end code paths. Requires 10+ consistent slanted samples. Sheet 101 all seed counts unchanged; total_segs increased slightly (PE 18→19, TERM 66→68).

---

## Part 3 — What to build next: the mapping system

### Goal

Transform the tracer's raw per-seed segments into a **junction graph + net-list**: every seed (terminal, cross-ref, PE label, etc.) becomes a node; every physical wire becomes an edge; every bus/dot becomes a shared node connecting multiple edges.

End result: `nets.json` for each sheet, where each net is a set of seeds that are all electrically connected. Useful for BOM validation, signal tracing, sheet-to-sheet continuity checking.

### Architecture — three layers

```
┌─────────────────────────────────────────────────────────────┐
│ Layer 1 — TRACER  (lives on claude/quizzical-jang)          │
│   Input:  PNG + CSV                                         │
│   Output: path-per-seed + event list                        │
│                                                             │
│   Walks wires pixel-by-pixel. Emits events (corner,         │
│   T_terminate, dot, blade, etc.). Doesn't know or care      │
│   about seed-to-seed connectivity.                          │
└─────────────────────────────────────────────────────────────┘
                            ↓
┌─────────────────────────────────────────────────────────────┐
│ Layer 2 — MAPPER  (new: claude/mapping)                     │
│   Input:  tracer output (all segments + events)             │
│   Output: segments.json, nets.json                          │
│                                                             │
│   2a. Merge dedup pass                                      │
│       Two traces whose paths overlap ≥90% are the same      │
│       physical wire. Merge into one segment tagged with     │
│       BOTH endpoint seeds.                                  │
│                                                             │
│   2b. Endpoint cluster pass                                 │
│       Group endpoints at the same bus/dot. Two T_terminate  │
│       events on the same horizontal line within overlapping │
│       x ranges = same bus. Two dot events within 10 px =    │
│       same junction.                                        │
│                                                             │
│   2c. Graph build pass                                      │
│       Union-find across (seed_id, cluster_id) pairs. Each   │
│       connected component = one net.                        │
└─────────────────────────────────────────────────────────────┘
                            ↓
┌─────────────────────────────────────────────────────────────┐
│ Layer 3 — consumer (future)                                 │
│   Cross-sheet continuity check, BOM validation,             │
│   net highlighting in UI, etc.                              │
└─────────────────────────────────────────────────────────────┘
```

### Why double-tracing is good (don't dedupe at trace time)

Every seed fires a trace regardless of whether the wire has been seen from the other end. Reasoning:

1. **Self-healing** — if one end's trace fails at an unhandled junction, the other end's trace might succeed.
2. **Verification** — two traces covering the same wire should overlap ~98%. Disagreement is a free bug signal.
3. **Branch disambiguation** — at a 3-wire junction, each of the 3 seed traces reveals a subset. All three together give the full junction.
4. **Cost is nothing** — currently ~150-230 traces per sheet in <10 s. Doubling is negligible.
5. **Cleanup is trivial** — the dedup happens in the mapper, not the tracer.

### File layout for the new branch

```
.claude/worktrees/mapping/     ← new worktree on claude/mapping
  trace/
    mapper.py                  ← NEW: clustering + graph build
    map_all_templates.py       ← NEW: runner, consumes trace outputs
    (small additions to trace_from_seed.py and templates.py — see below)
```

### Small tracer additions needed for the mapper

These plumb endpoint metadata through the events so the mapper doesn't re-parse binary:

1. **On `T_terminate` via `follow_diagonal`**, include bus metadata:
   ```python
   events.append({
       'type': 'T_terminate',
       'x': ..., 'y': ...,
       'bus_axis': 'H' or 'V',
       'bus_line': y_or_x_of_bus,
       'bus_extent': (lo_idx, hi_idx),  # how far the bar extends
       'via': 'diagonal_follow',
   })
   ```

2. **On `dot` events**, make sure `x`/`y` are the dot's center (not the trace's current position at detection).

3. **Stamp each trace result with `seed_id`** — currently passed as `label` to `trace_slope`, make sure it survives into output.

4. **Emit `segments.json` alongside the PNG** from `trace_all_templates.py`:
   ```json
   [
     {
       "seed_id": "XR_11_1_2",
       "seed_pos": [453, 2917],
       "seed_dir": "up",
       "path": [[454, 2917], ..., [436, 2623]],
       "events": [
         {"type": "diagonal_follow", "length": 11},
         {"type": "T_terminate", "x": 436, "y": 2623,
          "bus_axis": "H", "bus_line": 2620, "bus_extent": [300, 1300]}
       ]
     },
     ...
   ]
   ```

These changes can live on `claude/mapping`. Cherry-pick back to `claude/quizzical-jang` later if useful.

### Mapper algorithm detail

**Pass 2a — Trace merge dedup:**
```
for each pair of segments (s1, s2) where endpoints are within 10 px of each other:
    compute pixel-set overlap using Hausdorff distance or IoU
    if overlap >= 90%:
        merge into one segment tagged with [s1.seed_id, s2.seed_id]
```

**Pass 2b — Endpoint cluster:**
```
# Bus clusters (T_terminate events)
buses_H = group T_terminate endpoints by (round(bus_line/3)*3, bus_axis='H')
buses_V = same for vertical bars
# Dot clusters
dots = group dot endpoints with DBSCAN-style radius 10 px

each cluster gets a cluster_id
```

**Pass 2c — Graph build:**
```
nodes = seeds ∪ clusters
edges = segments, each linking segment.from_seed to segment.endpoint_cluster_id

union_find over edges
each connected component = one net

output nets.json:
[
  {
    "net_id": 0,
    "members": ["XR_11_1_2", "XR_11_1_2__2", ..., "BUS_1_H_y2620"],
    "bus_lines": [{"axis": "H", "line": 2620, "extent": [300, 1300]}],
    "dots": [],
    "segment_ids": [47, 48, ..., 58]
  },
  ...
]
```

### Quality checks / tests to drive the mapper

- **BUS 1 on sheet 102** — all 12 `=11/1.X` XREFs should end up in one net that also contains `BUS_1_H_y2620` (or whatever we label it). The 3 wires with longer traces should additionally link to the CB1 L1/L2/L3 terminal dots.
- **Cross-sheet continuity** — `=11/1.2` on sheet 102 and `/101.2` on sheet 11 should reference each other. (Not verifiable without sheet 11 in the pipeline.)
- **Known-good net on sheet 101** — CB1 phase L1: trace should link the XREF `=61/33.3` (or equivalent), the `-CB1` top seed, and the TERMINAL `L1` on the breaker. Verify manually once.

### Bootstrap command for the new branch

```bash
cd /Users/josephgorenflo/Documents/traceagentmain
git worktree add .claude/worktrees/mapping -b claude/mapping claude/quizzical-jang
cd .claude/worktrees/mapping
# now start building trace/mapper.py
```

---

## Part 4 — Deferred tracer threads (stay on `claude/quizzical-jang`)

These are known issues the tracer should still address, independent of the mapping work:

1. **Top XREFs (`=11+E3-CBB1:N`) going DOWN** — same label-stack interference as BUS 1 bottom XREFs, just on the other side. Apply the same step-through logic from `36e5237` to the bottom seed (walk below bbox looking for clean wire).

2. **Hollow-circle-as-event detector** — currently diagonal-follow handles the common case (wire→diagonal→bus). But a first-class `hollow_terminal` event would let us emit explicit bus-tap events rather than inferring via bar detection. Less urgent now.

3. **3/12 BUS 1 wires correctly trace further** — cx=584, 913, 1240 go through real corners to CB1 terminals at y=1441 and dead_end 15 px past the dot. The dot is detected (via `dot` event + 2 branches), then the trace dies. Review whether that's the desired stop or if we should honor the branch events and fire one of them.

4. **Pre-existing uncommitted bounds-safety fix** in `trace_from_seed.py` (6 lines) — a `locked_scan` IndexError guardrail. Not mine this session. Worth committing before next work.

5. **IPE on sheet 101** — `IPE` at cx=1007 has 62×32 bbox, orient=horizontal. Does NOT overlap any shared row on 101 (shared rows there are 756, 1380, 1479). Still seeds horizontally. Current output shows short dead_end traces — probably OK as-is, but worth verifying those seeds aren't hitting non-bus horizontal lines.

6. **PE__4_down on sheet 102** — DOWN seed from the right ground pad (3443, 896) walks down 2196 px AND spreads 598 px horizontally. Branches through a shared row (bus) causing the sideways spread. Need a rule: "if a vertical trace hits a horizontal bus that is a shared row, T_terminate instead of branching." Different problem from the seed-placement fix we did for IPE.

7. **Rectangle detection NOT YET BUILT** — from the original roadmap. See `INSTRUCTIONS_FOR_RECTANGLE_BRANCH.md`. Should be its own worktree.

---

## Part 5 — Working-style notes

- No image printing to chat (user has called this out; see memory `feedback_approach.md`).
- Describe image features by position, not by name, when debugging.
- Short iterative diffs preferred over big rewrites.
- Save renders to `extraction_sheet_NNN/` folders alongside the main repo; don't create new top-level extraction folders.
- Commit messages should explain *why*, include regression status, and show before/after counts or examples.
- Verify pixel data before proposing a fix — user will ask for the raw numbers.

---

## Part 6 — Quick reference: commands

```bash
# Tracer run, sheet 102
cd .claude/worktrees/quizzical-jang/trace
python3 trace_all_templates.py \
  --image /Users/josephgorenflo/Documents/traceagentmain/pipeline_500dpi/10_sheet_102.png \
  --csv   /Users/josephgorenflo/Documents/traceagentmain/pipeline_500dpi/10_sheet_102_paragraphs.csv \
  --output /Users/josephgorenflo/Documents/traceagentmain/extraction_sheet_102/all_templates_trace.png

# Text-merge rerun (regenerates all 3 sheets' CSVs)
cd .claude/worktrees/friendly-mendel
python3 pipeline.py /Users/josephgorenflo/Documents/traceagentmain/schematics/electrical/10.pdf \
    --schematic --dpi 500 --filter --annotate \
    --output /Users/josephgorenflo/Documents/traceagentmain/pipeline_500dpi \
    --knowledge trace_knowledge.json

# Check recent commits on each branch
cd .claude/worktrees/quizzical-jang && git log --oneline -10
cd .claude/worktrees/friendly-mendel && git log --oneline -10
```
