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
    net_id      INTEGER,
    PRIMARY KEY (sheet_id, seed_id)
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
CREATE INDEX idx_xref_target   ON xref_targets(tgt_section, tgt_page, tgt_pin);
CREATE INDEX idx_att_dst       ON seed_attachments(sheet_id, dst_seed_id);
CREATE INDEX idx_junc_seed     ON junctions(sheet_id, seed_id);
"""


N_COLS = 8


def _column_of(x: int | None, width: int) -> int | None:
    if x is None or width <= 0:
        return None
    col_width = width / N_COLS
    col = int(x // col_width) + 1
    return max(1, min(N_COLS, col))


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

        if width > 0:
            col_w = width / N_COLS
            for k in range(1, N_COLS + 1):
                lo = int((k - 1) * col_w)
                hi = int(k * col_w)
                center = int((k - 0.5) * col_w)
                cur.execute(
                    "INSERT INTO grid_columns (sheet_id, col_number, x_center, x_lo, x_hi) VALUES (?,?,?,?,?)",
                    (sheet_id, k, center, lo, hi),
                )
                stats["grid_columns"] += 1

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
            col = _column_of(x, width)
            cur.execute(
                """INSERT OR REPLACE INTO seeds
                   (sheet_id, seed_id, kind, base_id, direction, instance, x, y, grid_column, net_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (sheet_id, sid, parsed.kind, parsed.base_id, parsed.direction,
                 parsed.instance, x, y, col, nid),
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
