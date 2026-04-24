# Wire-label handoff for `claude/search-db`

**From:** `claude/search-db`
**To:** `claude/friendly-mendel` (text-merge branch)
**Date:** 2026-04-23

## Why

The search-db already resolves cross-sheet XREFs by grid-column pairing:

> A's XREF at column `a` labelled `/B.b` ↔ B's XREF at column `b` labelled `/A.a`

This works, but in places the column still holds multiple distinct XREFs
(e.g. sheet 101 col 4 has both `-Q1:PE /102.3` and `-Q1:1 /102.3`). To
break the tie we need the adjacent **wire tag** (`-Q1:1`, `-SG1-CBON:15`,
etc.), which is the physically unique label on the wire.

The data is already in `pipeline_500dpi/*_paragraphs.csv`; it just needs
consistent normalization before search-db can key off it.

## What search-db will consume per sheet

For every `-X…:…` wire tag row, we need:

| field              | notes                                                  |
|--------------------|--------------------------------------------------------|
| `text_normalized`  | **no spaces around dashes or colons**, case preserved  |
| `center_x`         | already present                                        |
| `center_y`         | already present                                        |
| `orientation`      | already present (horizontal / vertical)                |

## Current vs expected (samples from `10_sheet_101_paragraphs.csv`)

| `text_joined` (current)        | expected `text_normalized` |
|--------------------------------|----------------------------|
| `-Q1 : PE`                     | `-Q1:PE`                   |
| `-Q1 : 1`                      | `-Q1:1`                    |
| `10 - SG1 - CBON : 15`         | `10-SG1-CBON:15`           |
| `10 - SG1-120V : 21`           | `10-SG1-120V:21`           |
| `*= 61 / 4.1.2`                | `=61/4.1.2`                |

## Wire-tag shape (regex sketch)

```
(?:\d+-)?-?[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*(?:\+[A-Z0-9]+)?:\w+
```

Examples this should match: `-Q1:1`, `-Q1:PE`, `10-SG1-CBON:15`,
`10-SG1-120V:21`, `-SG1L2-PTM1+GCS`.

## Spatial rule search-db will apply (no action needed on your side)

For each XREF seed:

1. Filter paragraphs on the same sheet to rows with wire-tag shape.
2. Keep those within ~150 px above the seed AND in the same grid column.
3. If exactly one matches → store as the seed's `wire_tag`.
4. Zero or multiple → leave null; column pairing alone has to suffice.

So the only thing search-db needs from the merge pipeline is **clean,
position-accurate text rows**.

## Nice-to-have (optional)

- A `text_kind` column on every paragraph row, tagging it as one of:
  `wire_tag | xref | component_id | note | other`.
  Would let search-db filter without re-parsing via regex.

## Not needed

- Re-OCR — search-db will not ask for it.
- Re-merging — the current merge output is fine once spacing is normalized.
- Any write-side coupling to the DB — we only read the CSVs.

## Verification (once the CSVs are updated)

Search-db will run, on sheet 101, something like:

```
column 4 XREFs on sheet 101 with /102.3 or /102.4:
  -Q1:PE  /102.3  at (2241, 2995)
  -Q1:1   /102.3  at (2373, 2996)
  -Q1:2   /102.4  at (2503, 2998)
  -Q1:3   /102.4  at (2635, 2998)

column 3 XREFs on sheet 102 with /101.4:
  -Q1:1   /101.4  at (<x>, <y>)  ← unique tiebreaker for 101 col 4 -Q1:1
```

If every `/102.x` row on sheet 101 has a distinct normalized wire_tag,
we're done.
