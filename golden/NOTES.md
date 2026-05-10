# Golden regression set — notes & known drift

## 2026-05-10 — 13-sheet consolidated baseline (pass-2 + --strict, all PASS)

User reviewed all 13 sheets visually and confirmed correctness. Two
major code changes converge in this checkpoint:

1. **Pass-2 dot-driven branch tracing** (commits `f57cc00` + `73de4b7`)
   — after the primary trace pass, every detected dot becomes a
   candidate seed in 4 directions. The same TERMINAL rules apply
   (shared-row suppression, snap-to-wire, coverage check). Catches
   cross-link wires and missed dot-to-dot connections.
2. **Scan detector `--strict` mode** (commit `864b512`) — drops
   row/col-mergers and outer hulls that contain an interior divider
   line. `check_golden.py` now invokes `detect_rectangles_scan.py`
   with `--strict` by default. Sheet 11/10 dropped from 49 rects
   (over-firing) to 13.

`golden/manifest.json` now lists **13 sheets** (8 originals + 11/6,
11/7, 11/8, 11/9, 11/10 added at this checkpoint). All 13 PASS.

### Combined per-sheet effects

| Sheet | paragraphs | segments | nets | buses | dots | rectangles |
|---|---|---|---|---|---|---|
| 10/101 | 169 | 126 | 71 | 1 | 22 | 6 |
| 10/102 | 216 | 197 | 91 | 18 | 54 | 7 |
| 10/103 | 111 | 94 | 53 | 0 | 26 | 4 |
| 11/1 | 178 | 195 | 111 | 5 | 23 | 4 |
| 11/2 | 183 | 195 | 108 | 5 | 23 | 4 |
| 11/3 | 71 | 92 | 61 | 0 | 3 | 5 |
| 11/4 | 70 | 92 | 62 | 0 | 3 | 5 |
| 11/5 | 61 | 88 | 53 | 0 | 11 | 0 |
| 11/6 | 62 | 88 | 53 | 0 | 11 | 0 |
| 11/7 | 174 | 254 | 177 | 0 | 17 | 9 |
| 11/8 | 144 | 234 | 147 | 0 | 23 | 0 |
| 11/9 | 74 | 102 | 67 | 0 | 9 | 0 |
| 11/10 | 136 | 215 | 98 | 0 | 39 | 13 |

This is the new reference baseline before expanding to additional
sheets in section 11 (and beyond).

---

## Re-baseline `rectangles` counts after rectangle-finder tuning

The `rectangles` count in each `counts.json` was captured during the
initial golden build on `claude/pipeline-generalize @ 01d8246`. Active
work on the rectangle finder is happening on `claude/rectangle-fixes`,
so these counts are expected to drift as that work lands.

When the rectangle smoothing/tuning is complete, re-baseline:

```bash
# From a clean working tree on the branch with the new finder:
python3 scripts/check_golden.py
# For any sheet whose only failure is `rectangles`, update the
# counts.json with the new value (paragraphs / segments / nets /
# buses / dots should remain unchanged — those are the stability
# signals).
```

A `--update-baseline` flag for `check_golden.py` is a reasonable
addition at that time so re-baselining is a single command.

### Currently drifting sheets

After `dacb0ca` (TERMINAL_TEMPLATE motor-pin regex), two sheets
have rectangle-only drift:

- **`11_sheet_1`**: expected `rectangles=9`, current pipeline
  produces `10` (+1).
- **`11_sheet_4`**: expected `rectangles=5`, current pipeline
  produces `6` (+1).

Both are rectangle-finder noise from the new motor-pin seeds
(every new seed shifts the wire-mask coverage slightly, which
can flip Hough-line pairing on a per-rectangle basis). Both
expected to settle when the rectangle-finder work lands on
`claude/rectangle-fixes`. **Don't re-baseline these two until
that work merges forward** — they're the diagnostic signal that
the rectangle finder needs attention.

`10_sheet_102` and `10_sheet_103` were re-baselined when the
motor-pin regex (`dacb0ca`) landed: segments / nets / dots /
rectangles all shifted with the new motor-terminal seeds.

`10_sheet_102` was re-baselined again when Rule M (`1474047`)
landed: it synthesizes missing motor-pin sibling labels (1U, 1V,
4V, 4W on that sheet) that Google Vision dropped, adding +4
paragraphs and propagating through to +6 segments / +14 nets /
−3 dots. Those shifts are upstream of the rectangle finder and
represent correct new behavior.

## What `check_golden.py` is sensitive to

- **Stable across re-runs (high signal):** paragraphs, segments,
  nets, buses, dots. These come from the OCR + paragraph filter +
  tracer + mapper layers, all of which are deterministic given the
  same inputs.
- **Less stable during active development:** rectangles. The Hough +
  pairing pipeline can shift by 1–2 rects when the wire-mask coverage
  changes. Treat rectangle-only failures as a re-baseline candidate,
  not a regression, when rectangle code is in flight.

## 2026-05-08 — Re-baseline 10/103 after Rule R + Rule S

Two new paragraph-filter rules landed on `claude/friendly-mendel`:

- **Rule R** (`split_phase_pin_prefix`) — splits a leading L1/L2/L3
  (or V1/V2/V3) off a paragraph when the glyph gap to the next word
  is >=30 px.  Fires twice in the corpus: 10/103 idx 23 (`L3 PE`)
  and 11/10 idx 57 (`L3 PE - busbar` on -DBK3 bottom row).
- **Rule S** (`fuzz_single_char_misread`) — corrects two single-
  character OCR misreads on terminal-numbering rows: bare `&` -> `8`
  (unconditional) and bare `0` -> `9` (gated on a same-row `8`
  neighbor within 150 px x / ±10 px y).  Fires twice on 10/103
  FAN CONTROLLER row (terminals 8 and 9).

Combined effect on 10/103:

| Count | old | new | Δ | reason |
|---|---|---|---|---|
| paragraphs | 109 | 111 | +2 | Rule R splits `L3 PE` into 2 paragraphs (+1); Rule Q now synthesizes the missing `L2` at cy=1413 because L1 + L3 are visible siblings (+1) |
| segments | 84 | 92 | +8 | new wire-trace seeds from synthesized `L2`, split `L3` and `PE`, and corrected `8`/`9` terminals |
| nets | 53 | 55 | +2 | downstream of the new segments |
| buses / dots / rectangles | unchanged | | | rule changes did not affect dense-zone or rectangle layers |

Other 7 sheets unchanged.  10/102 had a transient +1 paragraph from
OCR variance (Google Vision split `2000AF1200AT` into two paragraphs
this run); not from Rule R or S, expected to flip back on a future
run, so its baseline is left alone.

Commits: `8e1a1b5` (Rule R), `3ddb160` (Rule S).

## 2026-05-03 — Golden baseline switched to scan detector (8/8 PASS)

`scripts/check_golden.py` now invokes `detect_rectangles_scan.py`
(Method B, scan-based) instead of the old `detect_components.py`
(Hough-line pairing). All 8 sheets pass cleanly against the new
baseline:

| Sheet | paragraphs | segments | nets | buses | dots | rectangles |
|---|---|---|---|---|---|---|
| 10/101 | 169 | 125 | 71 | 1 | 21 | 9 |
| 10/102 | 216 | 192 | 95 | 18 | 49 | 9 |
| 10/103 | 109 | 84 | 53 | 0 | 24 | 5 |
| 11/1 | 177 | 193 | 110 | 5 | 15 | 7 |
| 11/2 | 182 | 193 | 109 | 5 | 14 | 7 |
| 11/3 | 71 | 92 | 61 | 0 | 3 | 6 |
| 11/4 | 70 | 92 | 62 | 0 | 3 | 6 |
| 11/5 | 61 | 88 | 55 | 0 | 0 | 0 |

Sheet 11/3 was added to the manifest at this checkpoint (was
previously not in the regression set; included now because it
exercises both Rule K and the scan detector's clean handling of
the SS1 selector-switch geometry).

This baseline incorporates all the recent text-merge / tracer /
scan-detector work that landed across `claude/friendly-mendel`,
`claude/trace-fixes`, and `claude/rectangle-fixes`:

- Rules K, L, M, N (paragraph filter)
- Motor-pin terminal regex
- Family resolver `snap_radius` widened 15→25
- XREF y-snap scans past bbox edges, not inside
- Horizontal-seed block for Rule-N-corrected anchors
- Two-pass enumeration removed from scan detector (clean wires
  mask SS1 directly, two-pass was redundant)
- Flat output layout (scan detector writes alongside other per-
  sheet artifacts, no nested sub-folder)

Use this as the new reference for the next set of sheets. When
adding new sheets to the regression, follow the same pattern:

1. Run the full pipeline + tracer + scan detector on the new sheet.
2. Add it to `golden/manifest.json` with pdf + page + note.
3. Capture counts into `golden/<sheet_id>/counts.json`.
4. Re-run `python3 scripts/check_golden.py` to confirm 100% PASS.

---

## 2026-05-02 — Method B (scan detector) visually validated

After Method A was removed from `detect_rectangles_scan.py` (commit
`e532883` on `claude/rectangle-fixes`), the user ran the scan detector
on 8 sheets — section 10 (101/102/103) and the first 5 pages of
section 11 (1, 2, 3, 4, 5) — and confirmed the rectangles **and** the
wire traces look solid. Counts captured at this checkpoint:

| Sheet | Method B rect count |
|---|---|
| 10/101 | 6 |
| 10/102 | 9 |
| 10/103 | 5 |
| 11/1 | 7 |
| 11/2 | 7 |
| 11/3 | 5 |
| 11/4 | 5 |
| 11/5 | 0 |

**Two known issues remaining before regression integration:**

1. **Missed wire seed on 11/2** — single label that doesn't generate a
   trace seed. Investigate which label is unseeded (open the trace
   overlay, cross-reference paragraphs CSV); fix on either
   `claude/trace-fixes` (template regex gap) or `claude/friendly-mendel`
   (paragraph filter / OCR gap), depending on whether the label is
   correctly OCR'd or mangled.

2. **Missed rectangle on 11/3 and 11/4** — same rect missing on both
   sheets. Merged lines look correct, so root cause is suspected to be
   pixel-tolerance in `detect_rectangles_scan.py`'s corner pairing or
   coverage check. Fix on `claude/rectangle-fixes`. Likely candidates:
   `CORNER_TOL`, `METHOD_B_X_PAD`, `SIDE_COVERAGE`, or line-merge
   threshold.

After both fixes land and merge forward, **re-run the scan detector on
all 8 sheets** to confirm new counts, then plug
`detect_rectangles_scan.py` into `scripts/check_golden.py` and
re-baseline `golden/<sheet>/counts.json` rectangles.

The 5/7 vs 7/7 PASS state in the existing regression baseline still
references `detect_components.py` (the old Hough-pairing detector),
not the scan detector. That switch is the final integration step,
gated on the two issues above.

## Re-baseline after pass-2 dot-driven branch tracing

`f57cc00` (pass-2 dot-driven branch tracing) plus subsequent fix to
the coverage check that was false-firing on perpendicular crossings
(now requires the path to actually walk the direction, not just
cross through one point in the band).

Pass-2 takes every detected dot as a candidate seed, generates 4-
direction candidates with the same rules as TERMINAL (shared-row/
column suppression, snap_seed_to_wire, coverage check), and traces
any directions that primary seeds didn't cover.  This catches cross-
link wires that connect phases in multi-pole switch components like
S10 on sheet 11/10.

Re-baselined sheets:

- **10_sheet_101**: segments 125→126 (+1), dots 21→22 (+1).  Pass-2
  found one new dot at (884, 1899) — a left-going wire from a busbar
  dot that no primary seed had followed.
- **10_sheet_102**: segments 192→197 (+5), nets 95→91 (-4),
  dots 49→54 (+5).  Pass-2 found 5 new dots; 4 of them merged
  previously-disconnected nets.
- **10_sheet_103**: segments 92→94 (+2), nets 55→53 (-2),
  dots 24→26 (+2).  Two upward branches discovered above existing
  busbar dots.
- **11_sheet_1**: nets 112→111 (-1), dots 15→23 (+8).  Mostly the
  hollow-ring detection from `58a12b4`; pass-2 contribution merged
  one net.
- **11_sheet_2**: nets 111→108 (-3), dots 14→23 (+9).  Same as 11/1.
- **11_sheet_5**: nets 55→53 (-2), dots 0→11 (+11).  Hollow-ring
  detection only — sheet 11/5 had no recognized dots before this.

`paragraphs`/`buses`/`rectangles` unchanged on all sheets (those are
unaffected by trace coverage changes).
