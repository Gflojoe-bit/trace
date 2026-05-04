# Search database — handoff to a new chat / branch

**Prepared on:** 2026-04-21
**Mapping state at hand-off:** `claude/mapping` @ `ffaa534`
**Tracer state at hand-off:** `claude/quizzical-jang` @ `d1909b3` (merged into `claude/mapping`)
**Text-merge state at hand-off:** `claude/friendly-mendel` @ `fd199b1`
**Target branch to build on:** `claude/search-db` (worktree is already created, see bottom)

---

## Part 1 — What exists now (tracer → mapper)

Three worktrees form a pipeline:

```
friendly-mendel  (OCR + text merge)
      │  CSV of filtered paragraphs per sheet
      ▼
quizzical-jang  (tracer)
      │  per-seed path + events
      ▼
mapping  (this branch)
      │  segments.json → segments_enriched.json + nets.json
      ▼
search-db  (NEXT — to build)
      │  SQLite + query CLI
      ▼
future: UI / cross-sheet auditing
```

All outputs for a sheet live in `/Users/josephgorenflo/Documents/traceagentmain/extraction_sheet_NNN/`:

| File                       | Producer                  | Purpose                                 |
|----------------------------|---------------------------|------------------------------------------|
| `all_templates_trace.png`  | `trace_all_templates.py`  | Per-seed-colour trace overlay            |
| `segments.json`            | `trace_all_templates.py`  | Raw tracer dump — paths + events         |
| `nets.json`                | `mapper.py`               | Connected-component net-list             |
| `nets.png`                 | `mapper.py`               | Net-coloured overlay                     |
| `segments_enriched.json`   | `mapper.py`               | Per-segment start / end / junctions      |

**Current sheet counts** (after the 4 false-positive fixes Joseph added
on `claude/quizzical-jang`: `d1909b3`, `0fa8c69`, `07f40c7`, `227001f`):

| Sheet | Segments | Nets | Multi-seed nets | Buses | Dots |
|-------|----------|------|-----------------|-------|------|
| 101   | 125      | 70   | 18              | 1     | 21   |
| 102   | 178      | 89   | 36              | 18    | 41   |
| 103   |  68      | 47   | 11              | 0     | 22   |

---

## Part 2 — Output file formats (the DB's inputs)

### `segments_enriched.json`

```jsonc
{
  "image": ".../10_sheet_102.png",
  "segments": [
    {
      "seed_id":  "XR_11_1_2__3_top",
      "kind":     "XREF",                         // CB|PB|XREF|TERM|PE|PE_BUSBAR|PE_WIRE_LABEL|CT
      "start":    {"x": 586, "y": 2936, "seed_id": "XR_11_1_2__3_top", "dir": "up"},
      "end": {
        "type":   "dead_end",                     // T_terminate|dead_end|stub_end|diagonal|boundary|out_of_bounds|stall|fuse_giveup
        "x": 324, "y": 1426,
        "on_seeds": ["T_L1_up"],                  // other seeds within SEED_PROX_PX of end point
        "bus": { "axis": "H", "line": 2623,       // only when type == T_terminate and a bus was clustered
                 "extent": [300, 1300],
                 "cluster_idx": 7 }
      },
      "junctions": [
        {"type": "dot", "x": 324, "y": 1441, "dot_cluster_idx": 6},
        {"type": "through_seed", "x": 586, "y": 2936,
         "seed_id": "XR_11_E3_CBB1_11__3_bottom"},
        {"type": "branch", "x": ..., "y": ...}
      ],
      "passes_through_seeds": ["XR_11_E3_CBB1_11__3_bottom", "T_0_up", ...],
      "ends_on_seeds":        ["T_L1_up"]
    }
  ]
}
```

- **`junctions`** mixes dot events (real junction dots on the schematic)
  with `through_seed` pseudo-events (the path passed within `SEED_PROX_PX`
  = 20 pixels of another seed's start position). `through_seed` entries
  carry the other seed's id.
- **`dot_cluster_idx`** links back to the clusters enumerated in `nets.json`'s
  bus/dot lists — same number, same cluster.

### `nets.json`

```jsonc
{
  "image": ".../10_sheet_102.png",
  "n_segments": 178, "n_nets": 89, "n_buses": 18, "n_dots": 41,
  "nets": [
    {
      "net_id": 0,
      "seed_ids": ["T_0_down", "T_0_up", "T_L1_down", "T_L1_up",
                   "XR_11_1_2__3_bottom", "XR_11_1_2__3_top"],
      "buses": [{"axis": "V", "line": 584, "extent": [2619, 2940]}],
      "dots":  [{"x": 324, "y": 1441}],
      "node_count": 16
    }
  ]
}
```

Nets are sorted by seed count descending. `net_id` is per-sheet only.

### `segments.json` (the raw tracer output — only needed if the DB wants event-level detail)

Same top-level shape; each segment carries its full `sub_paths` (list of
polylines split at corners), a list of `events`, and `branches`. See
`trace_all_templates.py:result_to_segment()` for the exact fields.

---

## Part 3 — Seed ID naming conventions (CRITICAL for the DB parser)

The seed_id is the primary key for almost everything. The grammar is set
by the resolvers in `trace/templates.py` (`_xref_seed_id`,
`_terminal_seed_id`, `_pe_seed_id`, `_ct_seed_id`, `_pe_wire_seed_id`).

Direction suffixes (`_top`, `_bottom`, `_left`, `_right`, `_up`, `_down`)
are always the last underscore-delimited token. The base id is everything
before that suffix. When the same anchor produces more than one seed
group of the same base id, a `__N` instance suffix is appended before the
direction (e.g. `XR_11_1_2__3_top` = 3rd instance of `=11/1.2` top seed).

### Cross-reference seeds (`XR_…`)

Encoded from the OCR text:

| CSV text         | seed_id (top form)           | Meaning                               |
|------------------|-------------------------------|---------------------------------------|
| `=11/1.2`        | `XR_11_1_2_top`               | section 11, page 1, pin 2             |
| `=61/4.1.3`      | `XR_61_4_1_3_top`             | section 61, page 4, pin 1, sub-pin 3  |
| `/102.3`         | `XR_same_102_3_top`           | **same section**, page 102, pin 3     |
| `/102.8.10.120V.6` | `XR_same_102_8_10_120V_6_top` | mixed alphanumeric — rare             |

Key decoding rules for the DB:

- **`XR_NNN_P_L…_dir`** → cross-SECTION reference. Target `(section=NNN, page=P, pin=L[.SL…])`.
- **`XR_same_P_L…_dir`** → cross-PAGE within the same section. Target `(section=CURRENT_SHEET.section, page=P, pin=L[.SL…])`.
- **`__N`** instance suffix = OCR returned this label multiple times; all
  instances refer to the same `(section, page, pin)` tuple. Keep them
  distinct in the seeds table but link them as aliases.

### Terminal seeds (`T_…`)

Plain terminal strip labels. The seed_id is the OCR text with dashes→
underscores, plus direction. No target encoding — these are physical
terminals on the current sheet only.

| CSV text | seed_id (example)    | Notes                                  |
|----------|----------------------|----------------------------------------|
| `L1`     | `T_L1_up`            | Often at a breaker terminal             |
| `V2`     | `T_V2_up`            | Voltage test point                      |
| `15`     | `T_15_up`            | Numbered terminal strip                 |
| `011`    | `T_011_up`           | Zero-padded (sheet 102)                 |

### PE (ground) seeds

| Pattern             | Seeds emitted                    | Notes                          |
|---------------------|----------------------------------|---------------------------------|
| `PE` exact          | `PE_up / PE_down / PE_left / PE_right` | Terminal-strip PE             |
| `PE-busbar`         | `PE_busbar_{up,down,left,right}` | Standalone PE bar anchor        |
| `PE`-suffixed label | `PEW_<id>_{up,down,…}`           | Wire label whose text ends `PE` |
| `__N` instance      | `PE__2_up` etc.                  | Multiple PE labels on the sheet |

### Other

| Prefix   | Example         | Source                           |
|----------|-----------------|-----------------------------------|
| `CB`/`L` | `L1_top`, `CB1` | Circuit-breaker phase seeds       |
| `CT`     | `CT1_up`        | Current transformer secondaries    |
| `PB`     | `PB1_top`       | Push-button / panel label         |

`XR_11_E3_CBB1_11__N_…` — these are NOT valid cross-refs; they're compound
terminal-IDs like `=11+E3-CBB1:11`. Commit `07f40c7` **narrowed the XREF
regex** to exclude them, but you may still see them in older
`segments.json` dumps if rerun on an outdated tracer. If you see an
XREF seed id containing a letter cluster after the first three fields,
treat it as unclassified.

---

## Part 4 — What to build: search database

### Goal

Given any seed anywhere in the pipeline, the user can ask:

1. **"What is this seed electrically connected to?"** → net members (within-sheet via `net_members`, across sheets via cross-page XREF chain)
2. **"Where does `/102.3` on sheet 101 continue?"** → follow to sheet 102, find the matching endpoint, return its net

### Suggested SQLite schema

```sql
-- One row per physical sheet in the pipeline
CREATE TABLE sheets (
    sheet_id   INTEGER PRIMARY KEY,
    name       TEXT UNIQUE NOT NULL,          -- '101', '102', '103'
    section    INTEGER NOT NULL,              -- 10 for these three
    image_path TEXT NOT NULL
);

-- Every seed
CREATE TABLE seeds (
    sheet_id   INTEGER REFERENCES sheets,
    seed_id    TEXT NOT NULL,                 -- e.g. 'XR_11_1_2__3_top'
    kind       TEXT NOT NULL,                 -- XREF|TERM|PE|CB|...
    base_id    TEXT NOT NULL,                 -- seed_id minus direction + instance
    direction  TEXT,                          -- up/down/left/right
    instance   INTEGER DEFAULT 1,             -- from __N suffix
    x          INTEGER, y INTEGER,
    net_id     INTEGER,                       -- FK into nets
    PRIMARY KEY (sheet_id, seed_id)
);

-- For every XREF seed: parsed target (section, page, pin, sub_pin)
CREATE TABLE xref_targets (
    sheet_id   INTEGER,
    seed_id    TEXT,
    tgt_section INTEGER,                      -- NULL if XR_same_* (=> current sheet's section)
    tgt_page   INTEGER NOT NULL,              -- the page/sheet number referenced
    tgt_pin    TEXT NOT NULL,                 -- '3' or '4.1.3' — keep as text to preserve sub-pins
    kind       TEXT NOT NULL,                 -- 'same' | 'cross_section'
    FOREIGN KEY (sheet_id, seed_id) REFERENCES seeds
);

-- One row per trace
CREATE TABLE segments (
    sheet_id   INTEGER,
    seed_id    TEXT,                          -- owner (starting seed)
    end_type   TEXT,
    end_x      INTEGER, end_y INTEGER,
    bus_axis   TEXT, bus_line INTEGER,
    bus_lo     INTEGER, bus_hi INTEGER,
    path_json  TEXT,                          -- sub_paths, only if you need replay
    PRIMARY KEY (sheet_id, seed_id)
);

-- Every (src, dst) pair from passes_through_seeds + ends_on_seeds
CREATE TABLE seed_attachments (
    sheet_id     INTEGER,
    src_seed_id  TEXT,
    dst_seed_id  TEXT,
    position     TEXT,                        -- 'middle' | 'end' | 'start'
    PRIMARY KEY (sheet_id, src_seed_id, dst_seed_id)
);

-- Junctions: dots + through_seeds along the path
CREATE TABLE junctions (
    sheet_id       INTEGER,
    seed_id        TEXT,
    type           TEXT,                      -- 'dot' | 'through_seed' | 'branch'
    x              INTEGER, y INTEGER,
    dot_cluster_idx INTEGER,
    through_seed_id TEXT,
    FOREIGN KEY (sheet_id, seed_id) REFERENCES segments
);

-- Nets
CREATE TABLE nets (
    sheet_id    INTEGER,
    net_id      INTEGER,
    n_seeds     INTEGER,
    n_buses     INTEGER,
    n_dots      INTEGER,
    PRIMARY KEY (sheet_id, net_id)
);

CREATE TABLE net_members (
    sheet_id    INTEGER,
    net_id      INTEGER,
    seed_id     TEXT,
    PRIMARY KEY (sheet_id, net_id, seed_id)
);

CREATE TABLE net_buses (
    sheet_id    INTEGER,
    net_id      INTEGER,
    axis        TEXT,
    line        INTEGER,
    lo          INTEGER, hi INTEGER
);

CREATE TABLE net_dots (
    sheet_id    INTEGER,
    net_id      INTEGER,
    x           INTEGER, y INTEGER
);

CREATE INDEX idx_seeds_base_id  ON seeds(base_id);
CREATE INDEX idx_seeds_net      ON seeds(sheet_id, net_id);
CREATE INDEX idx_xref_target    ON xref_targets(tgt_section, tgt_page, tgt_pin);
CREATE INDEX idx_att_dst        ON seed_attachments(sheet_id, dst_seed_id);
```

### Cross-sheet link resolution (the only non-trivial logic)

A `XR_same_102_3` seed on sheet 101 is SHEETS 101's reference to
"the point on sheet 102 labelled with pin `3`". To resolve it:

1. Parse the seed_id → `(tgt_section=10, tgt_page=102, tgt_pin='3')`.
2. On sheet 102, find seeds whose xref_targets point back:
   `tgt_section=10, tgt_page=101, tgt_pin='3'`   — a symmetric `/101.3` reference.
3. If multiple match, tie-break by proximity of bounding-box positions
   (cross-refs on the same wire tend to appear at similar y-ranges on
   both sheets) or just return all as candidates.

Every seed in the chain (src net + all targets' nets) is part of the
same logical electrical net when traced across sheets. Return that
union as the "extended net" for `follow <seed>` queries.

For **cross-section** XREFs (e.g. `XR_11_1_2` from section 10 to
section 11), we don't yet have section 11 sheets in the pipeline.
Surface these as **unresolved edges** — the user learns "this wire
continues into section 11, page 1, pin 2" without needing the rest
of the data today.

### Query CLI shape (what Joseph asked for)

```bash
# net containing this seed, on its sheet
python3 query.py net <seed_id> [--sheet NNN]
#  → table: net_id, n_seeds, buses, dots, member list (with kinds and positions)

# follow across sheets/sections (extended net)
python3 query.py follow <seed_id> [--sheet NNN]
#  → tree/table, one row per visited (sheet, seed_id)
#    + UNRESOLVED rows for cross-section refs not in the DB
```

Nice-to-have but not required by the initial request:

```bash
python3 query.py near <sheet> <x> <y> [--radius 50]   # spatial
python3 query.py connected <a> <b>                    # same extended net? y/n + chain
python3 query.py bus <sheet> H <line>                 # what lands on this bus
```

### Build/populate script

```bash
python3 build_db.py \
    --root /Users/josephgorenflo/Documents/traceagentmain \
    --db   trace_search.db
# Discovers extraction_sheet_*/ folders, reads nets.json + segments_enriched.json
# from each, parses seed_ids, resolves xref targets, writes the DB.
```

Keep it idempotent — drop-and-recreate the tables each run; cheap on
this data size.

---

## Part 5 — Pitfalls

1. **Position `position` of ends_on_seeds vs passes_through_seeds.** The
   mapper's `_attach_seeds_to_path` walks every 5th path point plus the
   last. A seed that coincides with both the start and the end position
   (e.g. a same-position top/bot pair) will be recorded with
   `position='end'` by the "promote to end" rule. This is usually fine —
   both positions mean "this wire touches that seed."

2. **Self-attachment.** The mapper already excludes `exclude_seg=si` so a
   segment cannot attach to its own seed. But the co-located top/bot
   pair of the SAME cross-ref label (e.g. `XR_11_1_2__3_top` and
   `…_bottom`) will attach to each other — that's correct: both are at
   the same label position, electrically identical.

3. **Multi-bus nets.** Some nets list an H bus and one or more V "buses"
   because `derive_bus_signature` picks the longer axis at a T-junction,
   and both the horizontal cross-bar and the vertical arriving wire run
   long near the endpoint. Treat V buses with very small extent (<100
   px) as probably-wire-not-bus in the DB if needed, but for
   connectivity queries they're correctly unioned into the net.

4. **Singleton nets.** About half the nets on each sheet have one seed
   (typical trace that dead-ended without reaching any labelled
   feature). They're real data — keep them in the DB, the user may
   still query them.

5. **Compound terminal-IDs.** `07f40c7` already filters `=11+E3-CBB1:11`
   shapes OUT of the XREF template, so you shouldn't see them in fresh
   output. If you parse seed_ids and a regex miss fires, treat it as
   `kind='XREF_unresolved'` rather than crashing.

6. **Cross-section section number collisions.** `XR_11_1_2` (section 11)
   and `XR_11_1_2` as a literal label on a sheet within section 11
   could conflict in a future build. Use `(section, page, pin)` tuples
   as the natural key, never the text form.

7. **Stale image paths.** `nets.json` records the absolute image path at
   the time of mapping. `build_db.py` should resolve relative to the
   extraction folder, not the stored path.

---

## Part 6 — Bootstrap commands for the new branch

```bash
# Worktree is already created at:
#   /Users/josephgorenflo/Documents/traceagentmain/.claude/worktrees/search-db
# branched off claude/mapping @ ffaa534.

cd /Users/josephgorenflo/Documents/traceagentmain/.claude/worktrees/search-db

# Expected final layout:
#   trace/build_db.py
#   trace/query.py
#   trace/seed_id_parser.py    (shared parser for XR_*, T_*, PE_*, CT_*, PB_*)
#   trace_search.db            (generated, gitignore it)

# Rerun the full pipeline end-to-end (one sheet):
python3 trace/map_all_templates.py \
  --image  /Users/josephgorenflo/Documents/traceagentmain/pipeline_500dpi/10_sheet_102.png \
  --csv    /Users/josephgorenflo/Documents/traceagentmain/pipeline_500dpi/10_sheet_102_paragraphs.csv \
  --outdir /Users/josephgorenflo/Documents/traceagentmain/extraction_sheet_102

# Populate DB (once build_db.py is written):
python3 trace/build_db.py \
  --root /Users/josephgorenflo/Documents/traceagentmain \
  --db   trace_search.db
```

---

## Part 7 — Verification targets for the DB/query CLI

When the tool is built, Joseph should be able to ask these and get
sensible answers:

1. `query.py net T_L1_up --sheet 102` → returns 4–6 seeds including
   `T_L1_down`, probably `XR_11_1_2__3_top/bot`, any XR_same_*
   pointing at sheet 102 pin 3.
2. `query.py follow XR_same_102_3_top --sheet 101` → starts on
   sheet 101, jumps to sheet 102, returns the combined extended net.
3. `query.py follow XR_11_1_2_top --sheet 102` → resolves locally,
   then lists ONE unresolved edge to section 11 page 1 pin 2.
4. `query.py near 102 324 1441` → the L1 junction dot on 102, should
   list several seeds grouped around it.

If the handoff gets the DB populated but these queries come back empty
on resolved paths, double-check the seed-id parser — that's the part
that's easy to get one regex character wrong on.

---

## Part 8 — Working-style reminders (Joseph)

- No image printing to chat.
- Describe by position, not by assumed name.
- Short iterative diffs, commit often, before/after counts in messages.
- Save outputs to `extraction_sheet_NNN/` folders alongside the main
  repo — don't create new top-level output dirs.
- Verify pixel / data samples before asserting behaviour. Show the
  raw numbers when debugging.
