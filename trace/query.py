"""CLI over trace_search.db. See SEARCH_DB_HANDOFF.md §4 for command shapes."""
from __future__ import annotations

import argparse
import sqlite3
from collections import deque
from pathlib import Path


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


COL_MARGIN = 60  # pixels of slop when treating a column as a window, not a hash


def _columns_for_x(conn, sheet_id: int, x: int | None, margin: int = COL_MARGIN) -> list[int]:
    """Return every grid column whose [x_lo-margin, x_hi+margin] window contains x.

    A seed near a column boundary belongs to both adjacent columns; the XREF
    match will still uniquely pick the right one via wire_tag + label pin.
    """
    if x is None:
        return []
    rows = conn.execute(
        """SELECT col_number FROM grid_columns
           WHERE sheet_id=? AND x_lo - ? <= ? AND ? <= x_hi + ?""",
        (sheet_id, margin, x, x, margin),
    ).fetchall()
    return [r["col_number"] for r in rows]


def _resolve_sheet_for_seed(conn, seed_id: str, sheet: str | None):
    cur = conn.cursor()
    if sheet is not None:
        row = cur.execute(
            """SELECT s.sheet_id, sh.name, sh.section, s.net_id, s.grid_column, s.x, s.y
               FROM seeds s JOIN sheets sh USING(sheet_id)
               WHERE s.seed_id=? AND sh.name=?""",
            (seed_id, sheet),
        ).fetchone()
        return row
    rows = cur.execute(
        """SELECT s.sheet_id, sh.name, sh.section, s.net_id, s.grid_column, s.x, s.y
           FROM seeds s JOIN sheets sh USING(sheet_id)
           WHERE s.seed_id=?""",
        (seed_id,),
    ).fetchall()
    if len(rows) == 1:
        return rows[0]
    if len(rows) == 0:
        return None
    print(f"[ambiguous] seed_id {seed_id} exists on multiple sheets; pass --sheet")
    for r in rows:
        print(f"  sheet={r['name']}  net_id={r['net_id']}")
    return None


def cmd_net(args):
    conn = _connect(args.db)
    row = _resolve_sheet_for_seed(conn, args.seed_id, args.sheet)
    if row is None:
        if conn.execute("SELECT 1 FROM seeds WHERE seed_id=?", (args.seed_id,)).fetchone():
            return 2
        print(f"[not found] seed_id {args.seed_id}")
        return 1
    sheet_id, name, section, net_id = row["sheet_id"], row["name"], row["section"], row["net_id"]
    if net_id is None:
        print(f"{args.seed_id} (sheet {name}) — not a member of any multi-seed net (singleton/unattached)")
        return 0

    net = conn.execute(
        "SELECT n_seeds, n_buses, n_dots, node_count FROM nets WHERE sheet_id=? AND net_id=?",
        (sheet_id, net_id),
    ).fetchone()
    members = conn.execute(
        """SELECT s.seed_id, s.kind, s.direction, s.x, s.y, s.grid_column, s.wire_tag,
                  x.tgt_section, x.tgt_page, x.tgt_pin, x.kind AS xref_kind
           FROM seeds s
           LEFT JOIN xref_targets x USING(sheet_id, seed_id)
           WHERE s.sheet_id=? AND s.net_id=?
           ORDER BY s.kind, s.seed_id""",
        (sheet_id, net_id),
    ).fetchall()
    buses = conn.execute(
        "SELECT axis, line, lo, hi FROM net_buses WHERE sheet_id=? AND net_id=?",
        (sheet_id, net_id),
    ).fetchall()
    dots = conn.execute(
        "SELECT x, y FROM net_dots WHERE sheet_id=? AND net_id=?",
        (sheet_id, net_id),
    ).fetchall()

    print(f"sheet {name} (section {section})  net_id={net_id}  "
          f"seeds={net['n_seeds']}  buses={net['n_buses']}  dots={net['n_dots']}  "
          f"nodes={net['node_count']}")
    print("  members:")
    for m in members:
        tgt = ""
        if m["xref_kind"] == "same":
            tgt = f"  → /{m['tgt_page']}.{m['tgt_pin']}"
        elif m["xref_kind"] == "cross_section":
            tgt = f"  → ={m['tgt_section']}/{m['tgt_page']}.{m['tgt_pin']}"
        wire = f"  [{m['wire_tag']}]" if m["wire_tag"] else ""
        print(f"    [{m['kind']:<14}] {m['seed_id']:<32}  "
              f"({m['x']},{m['y']}) col={m['grid_column']}{wire}{tgt}")
    if buses:
        print("  buses:")
        for b in buses:
            print(f"    {b['axis']}  line={b['line']}  extent=[{b['lo']},{b['hi']}]")
    if dots:
        print("  dots:")
        for d in dots:
            print(f"    ({d['x']},{d['y']})")
    return 0


def _find_symmetric_xrefs(conn, src_sheet_id: int, src_sheet_section: int,
                          src_sheet_name: str, src_x: int | None,
                          src_wire_tag: str | None,
                          tgt_section: int | None, tgt_page: int, tgt_pin: str,
                          xref_kind: str):
    """Column-window pairing (the `/NNN.C` suffix is the target's column):

        A at col `a` labelled `/B.b`  ↔  B at col `b` labelled `/A.a`

    Columns are windows, not hashes — a seed within COL_MARGIN pixels of a
    boundary belongs to both adjacent columns. We look up each side's
    candidate column numbers from the grid_columns table by actual x, and
    then check pin/back-ref consistency.

    Returns (tgt_sheet_row, [match rows]).
    """
    tgt_sheet = conn.execute(
        "SELECT sheet_id, name, section FROM sheets WHERE name=?",
        (str(tgt_page),),
    ).fetchone()
    if tgt_sheet is None:
        return None, []

    # Target pin must be a plain column number (1..8). If it's a dotted
    # sub-pin (e.g. '8.10.120V.6'), we can't pair it.
    try:
        tgt_col = int(tgt_pin)
    except ValueError:
        return tgt_sheet, []

    # Source columns (window on src's x against src sheet's grid_columns).
    src_cols = _columns_for_x(conn, src_sheet_id, src_x)
    if not src_cols:
        return tgt_sheet, []
    src_col_strs = [str(c) for c in src_cols]
    placeholders = ",".join("?" for _ in src_col_strs)

    # Target side: pin-label matches AND the target seed's x falls inside
    # tgt_col's window (x_lo - margin .. x_hi + margin).
    if xref_kind == "same":
        params = [tgt_sheet["sheet_id"], int(src_sheet_name)] + src_col_strs + \
                 [tgt_sheet["sheet_id"], tgt_col, COL_MARGIN, COL_MARGIN]
        back = conn.execute(
            f"""SELECT s.seed_id, s.net_id, s.grid_column, s.wire_tag, s.x
                FROM xref_targets x
                JOIN seeds s USING(sheet_id, seed_id)
                JOIN grid_columns g ON g.sheet_id=s.sheet_id AND g.col_number=?
                WHERE x.sheet_id=? AND x.kind='same'
                  AND x.tgt_page=? AND x.tgt_pin IN ({placeholders})
                  AND s.x BETWEEN g.x_lo - ? AND g.x_hi + ?""",
            [tgt_col, tgt_sheet["sheet_id"], int(src_sheet_name)]
            + src_col_strs + [COL_MARGIN, COL_MARGIN],
        ).fetchall()
    else:
        back = conn.execute(
            f"""SELECT s.seed_id, s.net_id, s.grid_column, s.wire_tag, s.x
                FROM xref_targets x
                JOIN seeds s USING(sheet_id, seed_id)
                JOIN grid_columns g ON g.sheet_id=s.sheet_id AND g.col_number=?
                WHERE x.sheet_id=? AND x.kind='cross_section'
                  AND x.tgt_section=? AND x.tgt_page=?
                  AND x.tgt_pin IN ({placeholders})
                  AND s.x BETWEEN g.x_lo - ? AND g.x_hi + ?""",
            [tgt_col, tgt_sheet["sheet_id"], src_sheet_section, int(src_sheet_name)]
            + src_col_strs + [COL_MARGIN, COL_MARGIN],
        ).fetchall()

    # Tiebreaker: if src has a wire_tag, prefer matches that share it.
    if src_wire_tag and len(back) > 1:
        tag_match = [b for b in back if b["wire_tag"] == src_wire_tag]
        if tag_match:
            return tgt_sheet, tag_match
    return tgt_sheet, back


def cmd_follow(args):
    conn = _connect(args.db)
    start = _resolve_sheet_for_seed(conn, args.seed_id, args.sheet)
    if start is None:
        print(f"[not found] seed_id {args.seed_id}")
        return 1

    # BFS over (sheet_id, net_id)
    visited_nets: set[tuple[int, int]] = set()
    unresolved: list[tuple[str, str, str]] = []  # (from_sheet, from_seed, target_desc)
    queue = deque()
    if start["net_id"] is not None:
        queue.append((start["sheet_id"], start["name"], start["section"], start["net_id"]))

    print(f"follow {args.seed_id} (sheet {start['name']})")
    while queue:
        sheet_id, sheet_name, section, net_id = queue.popleft()
        if (sheet_id, net_id) in visited_nets:
            continue
        visited_nets.add((sheet_id, net_id))

        members = conn.execute(
            """SELECT s.seed_id, s.kind, s.grid_column, s.wire_tag, s.x,
                      x.tgt_section, x.tgt_page, x.tgt_pin, x.kind AS xref_kind
               FROM seeds s
               LEFT JOIN xref_targets x USING(sheet_id, seed_id)
               WHERE s.sheet_id=? AND s.net_id=?
               ORDER BY s.seed_id""",
            (sheet_id, net_id),
        ).fetchall()

        print(f"  ▸ sheet {sheet_name}  net_id={net_id}  ({len(members)} seeds)")
        for m in members:
            col_tag = f" col={m['grid_column']}" if m["grid_column"] else ""
            wire_tag = f" {m['wire_tag']}" if m["wire_tag"] else ""
            line = f"      [{m['kind']:<14}] {m['seed_id']}{col_tag}{wire_tag}"
            if m["xref_kind"] is None:
                print(line)
                continue
            if m["xref_kind"] == "same":
                tgt_desc = f"/{m['tgt_page']}.{m['tgt_pin']}"
            else:
                tgt_desc = f"={m['tgt_section']}/{m['tgt_page']}.{m['tgt_pin']}"
            tgt_sheet, back = _find_symmetric_xrefs(
                conn, sheet_id, section, sheet_name, m["x"], m["wire_tag"],
                m["tgt_section"], m["tgt_page"], m["tgt_pin"], m["xref_kind"],
            )
            if tgt_sheet is None:
                print(f"{line}  → {tgt_desc}  [UNRESOLVED: sheet not in DB]")
                unresolved.append((sheet_name, m["seed_id"], tgt_desc))
                continue
            if not back:
                print(f"{line}  → {tgt_desc}  [UNRESOLVED: no symmetric xref]")
                unresolved.append((sheet_name, m["seed_id"], tgt_desc))
                continue
            tgt_names = [b["seed_id"] for b in back]
            print(f"{line}  → {tgt_desc}  [matches: {', '.join(tgt_names)}]")
            for b in back:
                if b["net_id"] is not None:
                    queue.append((tgt_sheet["sheet_id"], tgt_sheet["name"],
                                  tgt_sheet["section"], b["net_id"]))

    if unresolved:
        print("\nunresolved edges:")
        for sh, sd, td in unresolved:
            print(f"  sheet {sh}  {sd}  → {td}")
    return 0


def cmd_near(args):
    conn = _connect(args.db)
    sh = conn.execute("SELECT sheet_id, name FROM sheets WHERE name=?", (args.sheet,)).fetchone()
    if sh is None:
        print(f"[not found] sheet {args.sheet}")
        return 1
    r = args.radius
    rows = conn.execute(
        """SELECT seed_id, kind, x, y,
                  ((x-?)*(x-?) + (y-?)*(y-?)) AS d2
           FROM seeds WHERE sheet_id=?
             AND x BETWEEN ? AND ? AND y BETWEEN ? AND ?
           ORDER BY d2""",
        (args.x, args.x, args.y, args.y, sh["sheet_id"],
         args.x - r, args.x + r, args.y - r, args.y + r),
    ).fetchall()
    print(f"sheet {args.sheet}  near ({args.x},{args.y})  radius {r}")
    for row in rows:
        print(f"  [{row['kind']:<14}] {row['seed_id']:<32} ({row['x']},{row['y']})  d²={row['d2']}")
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="trace_search.db")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("net", help="show the net containing a seed")
    p.add_argument("seed_id")
    p.add_argument("--sheet", default=None)
    p.set_defaults(func=cmd_net)

    p = sub.add_parser("follow", help="follow a seed across sheets (extended net)")
    p.add_argument("seed_id")
    p.add_argument("--sheet", default=None)
    p.set_defaults(func=cmd_follow)

    p = sub.add_parser("near", help="seeds within radius of (x,y) on a sheet")
    p.add_argument("sheet")
    p.add_argument("x", type=int)
    p.add_argument("y", type=int)
    p.add_argument("--radius", type=int, default=50)
    p.set_defaults(func=cmd_near)

    args = ap.parse_args()
    return args.func(args) or 0


if __name__ == "__main__":
    raise SystemExit(main())
