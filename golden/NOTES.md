# Golden regression set — notes & known drift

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
