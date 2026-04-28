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

- **`11_sheet_4`** (Rule K case for `-SS1` + CONTROLAB): committed
  expectation is `rectangles=5`, current pipeline produces `6`. Stable
  at 6 across multiple runs. Expected to settle when rectangle finder
  lands.

The other 6 sheets pass cleanly (10/101, 10/102, 10/103, 11/1, 11/2,
11/5).

## What `check_golden.py` is sensitive to

- **Stable across re-runs (high signal):** paragraphs, segments,
  nets, buses, dots. These come from the OCR + paragraph filter +
  tracer + mapper layers, all of which are deterministic given the
  same inputs.
- **Less stable during active development:** rectangles. The Hough +
  pairing pipeline can shift by 1–2 rects when the wire-mask coverage
  changes. Treat rectangle-only failures as a re-baseline candidate,
  not a regression, when rectangle code is in flight.
