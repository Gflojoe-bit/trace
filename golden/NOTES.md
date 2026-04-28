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

None — all 7 sheets pass cleanly as of `1d4c83b` (Rule C
motor-terminal extension). Previously `11_sheet_4` was producing
6 rectangles vs. expected 5; the Rule C fuzz-correction set
(`Zu`→`2u`, `ZW`→`2W`, `Bu`→`8u`) changed seed placement enough
that the spurious rectangle no longer leaks.

This section will be updated whenever a sheet starts drifting again.

## What `check_golden.py` is sensitive to

- **Stable across re-runs (high signal):** paragraphs, segments,
  nets, buses, dots. These come from the OCR + paragraph filter +
  tracer + mapper layers, all of which are deterministic given the
  same inputs.
- **Less stable during active development:** rectangles. The Hough +
  pairing pipeline can shift by 1–2 rects when the wire-mask coverage
  changes. Treat rectangle-only failures as a re-baseline candidate,
  not a regression, when rectangle code is in flight.
