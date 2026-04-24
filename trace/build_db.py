"""Build trace_search.db from every extraction_sheet_*/ folder under --root.

Drop-and-recreate tables each run (handoff §4: "keep it idempotent").
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
from pathlib import Path

from trace.seed_id_parser import parse_seed_id


SCHEMA = """
DROP TABLE IF EXISTS sheets;
DROP TABLE IF EXISTS seeds;
DROP TABLE IF EXISTS xref_targets;
DROP TABLE IF EXISTS segments;
DROP TABLE IF EXISTS seed_attachments;
DROP TABLE IF EXISTS junctions;
DROP TABLE IF EXISTS nets;
DROP TABLE IF EXISTS net_members;
DROP TABLE IF EXISTS net_buses;
DROP TABLE IF EXISTS net_dots;
DROP TABLE IF EXISTS grid_columns;
DROP TABLE IF EXISTS wire_tags;

CREATE TABLE sheets (
    sheet_id   INTEGER PRIMARY KEY,
    name       TEXT UNIQUE NOT NULL,
    section    INTEGER NOT NULL,
    image_path TEXT NOT NULL,
    width      INTEGER,
    height     INTEGER,
    n_cols     INTEGER DEFAULT 8
);

CREATE TABLE grid_columns (
    sheet_id   INTEGER NOT NULL,
    col_number INTEGER NOT NULL,
    x_center   INTEGER,
    x_lo       INTEGER,
    x_hi       INTEGER,
    PRIMARY KEY (sheet_id, col_number)
);

CREATE TABLE seeds (
    sheet_id    INTEGER NOT NULL,
    seed_id     TEXT NOT NULL,
    kind        TEXT NOT NULL,
    base_id     TEXT NOT NULL,
    direction   TEXT,
    instance    INTEGER DEFAULT 1,
    x           INTEGER,
    y           INTEGER,
    grid_column INTEGER,
    wire_tag    TEXT,
    net_id      INTEGER,
    PRIMARY KEY (sheet_id, seed_id)
);

CREATE TABLE wire_tags (
    sheet_id    INTEGER NOT NULL,
    text        TEXT NOT NULL,
    x           INTEGER,
    y           INTEGER,
    orientation TEXT,
    grid_column INTEGER
);

CREATE TABLE xref_targets (
    sheet_id    INTEGER NOT NULL,
    seed_id     TEXT NOT NULL,
    tgt_section INTEGER,
    tgt_page    INTEGER NOT NULL,
    tgt_pin     TEXT NOT NULL,
    kind        TEXT NOT NULL,
    PRIMARY KEY (sheet_id, seed_id)
);

CREATE TABLE segments (
    sheet_id   INTEGER NOT NULL,
    seed_id    TEXT NOT NULL,
    end_type   TEXT,
    end_x      INTEGER,
    end_y      INTEGER,
    bus_axis   TEXT,
    bus_line   INTEGER,
    bus_lo     INTEGER,
    bus_hi     INTEGER,
    PRIMARY KEY (sheet_id, seed_id)
);

CREATE TABLE seed_attachments (
    sheet_id     INTEGER NOT NULL,
    src_seed_id  TEXT NOT NULL,
    dst_seed_id  TEXT NOT NULL,
    position     TEXT NOT NULL,
    PRIMARY KEY (sheet_id, src_seed_id, dst_seed_id)
);

CREATE TABLE junctions (
    sheet_id        INTEGER NOT NULL,
    seed_id         TEXT NOT NULL,
    type            TEXT NOT NULL,
    x               INTEGER,
    y               INTEGER,
    dot_cluster_idx INTEGER,
    through_seed_id TEXT
);

CREATE TABLE nets (
    sheet_id   INTEGER NOT NULL,
    net_id     INTEGER NOT NULL,
    n_seeds    INTEGER,
    n_buses    INTEGER,
    n_dots     INTEGER,
    node_count INTEGER,
    PRIMARY KEY (sheet_id, net_id)
);

CREATE TABLE net_members (
    sheet_id INTEGER NOT NULL,
    net_id   INTEGER NOT NULL,
    seed_id  TEXT NOT NULL,
    PRIMARY KEY (sheet_id, net_id, seed_id)
);

CREATE TABLE net_buses (
    sheet_id INTEGER NOT NULL,
    net_id   INTEGER NOT NULL,
    axis     TEXT NOT NULL,
    line     INTEGER,
    lo       INTEGER,
    hi       INTEGER
);

CREATE TABLE net_dots (
    sheet_id INTEGER NOT NULL,
    net_id   INTEGER NOT NULL,
    x        INTEGER,
    y        INTEGER
);

CREATE INDEX idx_seeds_base_id ON seeds(base_id);
CREATE INDEX idx_seeds_net     ON seeds(sheet_id, net_id);
CREATE INDEX idx_seeds_col     ON seeds(sheet_id, grid_column);
CREATE INDEX idx_seeds_wire    ON seeds(sheet_id, wire_tag);
CREATE INDEX idx_xref_target   ON xref_targets(tgt_section, tgt_page, tgt_pin);
CREATE INDEX idx_att_dst       ON seed_attachments(sheet_id, dst_seed_id);
CREATE INDEX idx_junc_seed     ON junctions(sheet_id, seed_id);
CREATE INDEX idx_wire_col      ON wire_tags(sheet_id, grid_column);
"""


N_COLS = 8


def _load_grid(folder: Path) -> list[int] | None:
    """Return 9 column boundary x-values (cropped coords) or None.

    Produced by trace.detect_column_grid and stored alongside the other
    extraction outputs at <extraction_sheet_XXX>/grid.json so it survives
    pipeline_500dpi regeneration by sibling branches.
    """
    grid_path = folder / "grid.json"
    if not grid_path.exists():
        return None
    try:
        d = json.load(open(grid_path))
        bounds = d.get("cropped_boundaries_x")
        if isinstance(bounds, list) and len(bounds) == N_COLS + 1:
            return bounds
    except Exception:
        pass
    return None


def _column_of(x: int | None, width: int, bounds: list[int] | None = None) -> int | None:
    """Map an x pixel to its grid column (1..8).

    If per-sheet boundaries are supplied, use them (the real drawing columns
    aren't equal — col 1 is narrower due to the title-block margin).
    Otherwise fall back to equal 1/8 divisions of width.
    """
    if x is None:
        return None
    if bounds is not None and len(bounds) == N_COLS + 1:
        for k in range(N_COLS):
            if bounds[k] <= x < bounds[k + 1]:
                return k + 1
        if x >= bounds[-1]:
            return N_COLS
        return 1
    if width <= 0:
        return None
    col_width = width / N_COLS
    col = int(x // col_width) + 1
    return max(1, min(N_COLS, col))


def _load_wire_tags(folder: Path, sheet_name: str, section: int, width: int,
                    bounds: list[int] | None = None) -> list[dict]:
    """Read paragraphs CSV and keep only text_kind='wire_tag' rows.

    The CSV lives next to the rendered image, e.g.
        pipeline_500dpi/10_sheet_102_paragraphs.csv
    We resolve it via sibling of the image_path stored in nets.json.
    """
    import csv
    # folder is /extraction_sheet_<name>/; the CSV is in pipeline_500dpi/.
    candidates = [
        folder.parent / "pipeline_500dpi" / f"{section}_sheet_{sheet_name}_paragraphs.csv",
    ]
    csv_path = next((p for p in candidates if p.exists()), None)
    if csv_path is None:
        return []
    tags = []
    with open(csv_path) as f:
        for row in csv.DictReader(f):
            if row.get("text_kind") != "wire_tag":
                continue
            try:
                cx, cy = int(row["center_x"]), int(row["center_y"])
            except (KeyError, ValueError):
                continue
            tags.append({
                "text": row.get("text_normalized") or row.get("text_nospace", ""),
                "x": cx,
                "y": cy,
                "orientation": row.get("orientation", ""),
                "grid_column": _column_of(cx, width, bounds),
            })
    return tags


def _match_wire_tag(seed_x: int, seed_y: int, seed_col: int | None,
                    tags: list[dict]) -> str | None:
    """Pick the wire_tag that stacks directly above/below the seed.

    The label and its XREF arrow share an x-column-stack on the sheet, so
    rank candidates by |dx| (x-distance) within the same grid_column. Accept
    the closest if it's within ~60 px AND clearly closer than the runner-up
    in x.
    """
    if not tags:
        return None
    # Wire label stacks directly above/below its XREF. Require tight x
    # alignment (|dx| <= 60) and vertical proximity (|dy| <= 400) so that
    # top-of-sheet and bottom-of-sheet label stacks in the same column don't
    # collide. grid_column is too coarse — labels straddling a column
    # boundary (e.g. x=1291 vs x=1306) still belong to the same XREF stack.
    cands = [t for t in tags if abs(t["y"] - seed_y) <= 400]
    if not cands:
        return None
    cands.sort(key=lambda t: abs(t["x"] - seed_x))
    best = cands[0]
    best_dx = abs(best["x"] - seed_x)
    if best_dx > 60:
        return None
    if len(cands) > 1:
        runner_dx = abs(cands[1]["x"] - seed_x)
        if runner_dx < best_dx * 2:
            return None
    return best["text"]


SHEET_DIR_RE = re.compile(r"^extraction_sheet_(\w+)$")
IMAGE_NAME_RE = re.compile(r"^(\d+)_sheet_(\w+)\.png$")


def discover_sheets(root: Path) -> list[tuple[str, int, Path, Path, Path]]:
    """Return list of (name, section, folder, nets_json, segments_enriched_json)."""
    out = []
    for entry in sorted(root.iterdir()):
        if not entry.is_dir():
            continue
        m = SHEET_DIR_RE.match(entry.name)
        if not m:
            continue
        name = m.group(1)
        nets = entry / "nets.json"
        enriched = entry / "segments_enriched.json"
        if not (nets.exists() and enriched.exists()):
            continue
        image_path = json.load(open(nets))["image"]
        im_name = Path(image_path).name
        im_m = IMAGE_NAME_RE.match(im_name)
        section = int(im_m.group(1)) if im_m else 0
        out.append((name, section, entry, nets, enriched))
    return out


def populate(conn: sqlite3.Connection, root: Path) -> dict:
    cur = conn.cursor()
    cur.executescript(SCHEMA)

    stats = {"sheets": 0, "seeds": 0, "xref_targets": 0, "segments": 0,
             "nets": 0, "attachments": 0, "junctions": 0, "grid_columns": 0}

    for i, (name, section, folder, nets_path, enriched_path) in enumerate(discover_sheets(root)):
        sheet_id = i + 1
        nets_doc = json.load(open(nets_path))
        enriched = json.load(open(enriched_path))
        image_path = nets_doc["image"]

        # Read image dimensions so grid-column math is exact (cropped PNG spans
        # the full schematic frame — 8 equal divisions per handoff §3 and
        # boundary_dimensions.json).
        width = height = 0
        if Path(image_path).exists():
            try:
                from PIL import Image
                with Image.open(image_path) as im:
                    width, height = im.size
            except Exception:
                pass

        cur.execute(
            "INSERT INTO sheets (sheet_id, name, section, image_path, width, height, n_cols) VALUES (?,?,?,?,?,?,?)",
            (sheet_id, name, section, image_path, width, height, N_COLS),
        )
        stats["sheets"] += 1

        bounds = _load_grid(folder)
        if width > 0:
            for k in range(1, N_COLS + 1):
                if bounds is not None:
                    lo, hi = bounds[k - 1], bounds[k]
                else:
                    col_w = width / N_COLS
                    lo = int((k - 1) * col_w)
                    hi = int(k * col_w)
                center = (lo + hi) // 2
                cur.execute(
                    "INSERT INTO grid_columns (sheet_id, col_number, x_center, x_lo, x_hi) VALUES (?,?,?,?,?)",
                    (sheet_id, k, center, lo, hi),
                )
                stats["grid_columns"] += 1

        wire_tags = _load_wire_tags(folder, name, section, width, bounds)
        for t in wire_tags:
            cur.execute(
                "INSERT INTO wire_tags (sheet_id, text, x, y, orientation, grid_column) VALUES (?,?,?,?,?,?)",
                (sheet_id, t["text"], t["x"], t["y"], t["orientation"], t["grid_column"]),
            )
        stats.setdefault("wire_tags", 0)
        stats["wire_tags"] += len(wire_tags)

        # seed -> net_id lookup built from nets.seed_ids
        seed_to_net = {}
        for net in nets_doc["nets"]:
            nid = net["net_id"]
            cur.execute(
                "INSERT INTO nets (sheet_id, net_id, n_seeds, n_buses, n_dots, node_count) VALUES (?,?,?,?,?,?)",
                (sheet_id, nid, len(net["seed_ids"]), len(net.get("buses", [])),
                 len(net.get("dots", [])), net.get("node_count")),
            )
            for sid in net["seed_ids"]:
                seed_to_net[sid] = nid
                cur.execute(
                    "INSERT OR IGNORE INTO net_members (sheet_id, net_id, seed_id) VALUES (?,?,?)",
                    (sheet_id, nid, sid),
                )
            for bus in net.get("buses", []):
                ext = bus.get("extent") or [None, None]
                cur.execute(
                    "INSERT INTO net_buses (sheet_id, net_id, axis, line, lo, hi) VALUES (?,?,?,?,?,?)",
                    (sheet_id, nid, bus["axis"], bus.get("line"), ext[0], ext[1]),
                )
            for dot in net.get("dots", []):
                cur.execute(
                    "INSERT INTO net_dots (sheet_id, net_id, x, y) VALUES (?,?,?,?)",
                    (sheet_id, nid, dot["x"], dot["y"]),
                )
            stats["nets"] += 1

        for seg in enriched["segments"]:
            sid = seg["seed_id"]
            parsed = parse_seed_id(sid)
            start = seg.get("start") or {}
            x, y = start.get("x"), start.get("y")
            nid = seed_to_net.get(sid)
            col = _column_of(x, width, bounds)
            tag = None
            if parsed.kind == "XREF" and x is not None and y is not None:
                tag = _match_wire_tag(x, y, col, wire_tags)
            cur.execute(
                """INSERT OR REPLACE INTO seeds
                   (sheet_id, seed_id, kind, base_id, direction, instance, x, y,
                    grid_column, wire_tag, net_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (sheet_id, sid, parsed.kind, parsed.base_id, parsed.direction,
                 parsed.instance, x, y, col, tag, nid),
            )
            stats["seeds"] += 1

            if parsed.kind == "XREF" and parsed.tgt_page is not None:
                cur.execute(
                    """INSERT INTO xref_targets
                       (sheet_id, seed_id, tgt_section, tgt_page, tgt_pin, kind)
                       VALUES (?,?,?,?,?,?)""",
                    (sheet_id, sid, parsed.tgt_section, parsed.tgt_page,
                     parsed.tgt_pin, parsed.xref_kind),
                )
                stats["xref_targets"] += 1

            end = seg.get("end") or {}
            bus = end.get("bus") or {}
            ext = bus.get("extent") or [None, None]
            cur.execute(
                """INSERT INTO segments
                   (sheet_id, seed_id, end_type, end_x, end_y,
                    bus_axis, bus_line, bus_lo, bus_hi)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (sheet_id, sid, end.get("type"), end.get("x"), end.get("y"),
                 bus.get("axis"), bus.get("line"), ext[0], ext[1]),
            )
            stats["segments"] += 1

            for j in seg.get("junctions", []):
                cur.execute(
                    """INSERT INTO junctions
                       (sheet_id, seed_id, type, x, y, dot_cluster_idx, through_seed_id)
                       VALUES (?,?,?,?,?,?,?)""",
                    (sheet_id, sid, j.get("type"), j.get("x"), j.get("y"),
                     j.get("dot_cluster_idx"), j.get("seed_id")),
                )
                stats["junctions"] += 1

            for dst in seg.get("passes_through_seeds", []) or []:
                cur.execute(
                    """INSERT OR IGNORE INTO seed_attachments
                       (sheet_id, src_seed_id, dst_seed_id, position) VALUES (?,?,?,?)""",
                    (sheet_id, sid, dst, "middle"),
                )
                stats["attachments"] += 1
            for dst in seg.get("ends_on_seeds", []) or []:
                # 'end' wins over 'middle' per handoff §5 pitfall 1
                cur.execute(
                    """INSERT INTO seed_attachments
                       (sheet_id, src_seed_id, dst_seed_id, position) VALUES (?,?,?,?)
                       ON CONFLICT(sheet_id, src_seed_id, dst_seed_id)
                       DO UPDATE SET position='end'""",
                    (sheet_id, sid, dst, "end"),
                )
                stats["attachments"] += 1

    conn.commit()
    return stats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True, help="directory containing extraction_sheet_* folders")
    ap.add_argument("--db", required=True, help="output sqlite path")
    args = ap.parse_args()

    root = Path(args.root)
    db_path = Path(args.db)
    if db_path.exists():
        db_path.unlink()

    conn = sqlite3.connect(str(db_path))
    stats = populate(conn, root)
    conn.close()

    print(f"Wrote {db_path}")
    for k, v in stats.items():
        print(f"  {k}: {v}")


if __name__ == "__main__":
    main()
