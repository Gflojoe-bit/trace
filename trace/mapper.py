#!/usr/bin/env python3
"""
Mapper — turn per-seed tracer output into a junction graph + net list.

Input:  segments.json emitted by trace_all_templates.py (--segments-json).
Output: nets.json (list of electrically-connected seed groups).

Algorithm
---------
1. Load segments. Every segment has a seed and a list of events; every
   event with (x, y) is a location on the wire the trace walked.

2. Build event records. Each record is a node in the union-find:
     seed_start     (one per segment)
     T_terminate    (bus contact, terminal endpoint)
     dot            (junction, mid-trace or terminal)
     stub_end, dead_end, diagonal, boundary, corner, blade, label,
     fuse_enter, fuse_exit, branch

3. Intra-segment union: every node belonging to the same trace is in the
   same net. A trace follows one continuous physical wire, so every event
   it emitted is electrically the same net. (Branches are recorded as
   'branch' event nodes — they do NOT merge with the wire they branched
   to unless another trace reaches that branch point.)

4. Endpoint clustering:
   - Bus clusters: T_terminate events tagged with a bus axis/line are
     grouped by (axis, quantized line) so multiple wires ending on the
     same bus land in one net. For each T_terminate, we re-derive the
     bus extent from the binary image.
   - Dot clusters: dot events within DOT_RADIUS_PX are unioned.
   - Proximity clusters: spatially-close dead_end / stub_end / diagonal
     events within a small radius are optimistically unioned too — this
     catches retraces of the same wire that ended near each other.

5. Union-find over all nodes.

6. Emit nets.json:
   [
     {
       "net_id": 0,
       "seed_ids": [...],
       "members": [...],     # ordered node labels
       "buses": [...],       # bus signatures this net sits on
       "dots": [...],        # dot centers
       "segment_ids": [...]  # seed_ids of segments in this net
     },
     ...
   ]
"""
from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np


# -----------------------------------------------------------------------------
# Tunables
# -----------------------------------------------------------------------------
# Bus clusters: two T_terminate events are on the same bus if their axis
# matches, their line coordinate is within BUS_LINE_TOL px, and their
# along-bus coordinates overlap (or are within BUS_GAP_TOL px).
BUS_LINE_TOL   = 6
BUS_GAP_TOL    = 40

# Dot clusters
DOT_RADIUS_PX  = 12

# Proximity clustering for dead_end / stub_end / diagonal
PROX_DEAD_PX   = 15

# Bus extent derivation: scan up to this many pixels along the axis
# from the T_terminate point to find the run of the horizontal/vertical bar.
BUS_EXTENT_SEARCH = 2000
BUS_BAR_THICK_MIN = 2
BUS_BAR_THICK_MAX = 10

# Events that carry a position we care about
LOCATED_EVENT_TYPES = {
    'T_terminate', 'dot', 'stub_end', 'dead_end', 'diagonal',
    'boundary', 'corner', 'blade', 'label',
    'fuse_enter', 'fuse_exit',
}

# Events that terminate a trace (the "end" of the segment)
TERMINAL_EVENT_TYPES = {
    'T_terminate', 'stub_end', 'dead_end', 'diagonal', 'boundary',
    'out_of_bounds', 'stall', 'fuse_giveup',
}

# Events that mark a junction mid-trace (something the mapper should list
# as a point on the wire where other things attach).
JUNCTION_EVENT_TYPES = {'dot', 'branch'}

# If a segment's end point lies within this radius of ANOTHER seed's
# start position, the two seeds are treated as connected by that segment.
SEED_PROX_PX = 20


# -----------------------------------------------------------------------------
# Bus extent derivation (from binary image)
# -----------------------------------------------------------------------------
def _binary_from_image(image_path: str) -> np.ndarray:
    img = cv2.imread(image_path)
    if img is None:
        raise RuntimeError(f'could not load image: {image_path}')
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    _, binary = cv2.threshold(gray, 140, 255, cv2.THRESH_BINARY_INV)
    return binary


def _bar_thickness_h(binary: np.ndarray, x: int, y: int,
                     max_thick: int = BUS_BAR_THICK_MAX + 4) -> int:
    """How many dark pixels in the vertical column around (x, y)? 0 if not on a bar."""
    H, W = binary.shape
    if not (0 <= x < W and 0 <= y < H) or not binary[y, x]:
        return 0
    up = 0
    for k in range(1, max_thick + 1):
        ny = y - k
        if 0 <= ny < H and binary[ny, x]:
            up += 1
        else:
            break
    down = 0
    for k in range(1, max_thick + 1):
        ny = y + k
        if 0 <= ny < H and binary[ny, x]:
            down += 1
        else:
            break
    return 1 + up + down


def _bar_thickness_v(binary: np.ndarray, x: int, y: int,
                     max_thick: int = BUS_BAR_THICK_MAX + 4) -> int:
    H, W = binary.shape
    if not (0 <= x < W and 0 <= y < H) or not binary[y, x]:
        return 0
    left = 0
    for k in range(1, max_thick + 1):
        nx = x - k
        if 0 <= nx < W and binary[y, nx]:
            left += 1
        else:
            break
    right = 0
    for k in range(1, max_thick + 1):
        nx = x + k
        if 0 <= nx < W and binary[y, nx]:
            right += 1
        else:
            break
    return 1 + left + right


def derive_bus_signature(binary: np.ndarray, x: int, y: int
                         ) -> Optional[Dict[str, Any]]:
    """
    Given a T_terminate point, figure out which axis the bar runs along
    and the extent of the bar.

    Approach: look for the thinnest orientation (horizontal bars are 2-3
    px thick vertically; they extend 50-300+ px horizontally). If
    vertical thickness is small and horizontal run is long, axis='H'.
    """
    H, W = binary.shape
    if not (0 <= x < W and 0 <= y < H):
        return None

    # Snap onto nearest dark pixel (bus walks may land 1-2 px off center)
    snap_r = 5
    best = None
    for dy in range(-snap_r, snap_r + 1):
        for dx in range(-snap_r, snap_r + 1):
            nx, ny = x + dx, y + dy
            if 0 <= nx < W and 0 <= ny < H and binary[ny, nx]:
                d = dx*dx + dy*dy
                if best is None or d < best[0]:
                    best = (d, nx, ny)
    if best is None:
        return None
    _, sx, sy = best

    th_v = _bar_thickness_h(binary, sx, sy)  # vertical column thickness
    th_h = _bar_thickness_v(binary, sx, sy)  # horizontal row thickness

    # Measure a run along each axis and pick the longer one (the bar runs
    # along its LONG axis).
    def run_h(cx: int, cy: int) -> Tuple[int, int]:
        lo, hi = cx, cx
        for k in range(1, BUS_EXTENT_SEARCH):
            nx = cx - k
            if nx < 0 or not binary[cy, nx]:
                break
            lo = nx
        for k in range(1, BUS_EXTENT_SEARCH):
            nx = cx + k
            if nx >= W or not binary[cy, nx]:
                break
            hi = nx
        return lo, hi

    def run_v(cx: int, cy: int) -> Tuple[int, int]:
        lo, hi = cy, cy
        for k in range(1, BUS_EXTENT_SEARCH):
            ny = cy - k
            if ny < 0 or not binary[ny, cx]:
                break
            lo = ny
        for k in range(1, BUS_EXTENT_SEARCH):
            ny = cy + k
            if ny >= H or not binary[ny, cx]:
                break
            hi = ny
        return lo, hi

    hlo, hhi = run_h(sx, sy)
    vlo, vhi = run_v(sx, sy)
    hlen = hhi - hlo
    vlen = vhi - vlo

    # Axis with the longer run wins.
    if hlen >= vlen:
        axis = 'H'
        line = sy
        extent = (hlo, hhi)
        length = hlen
        thickness = th_v
    else:
        axis = 'V'
        line = sx
        extent = (vlo, vhi)
        length = vlen
        thickness = th_h

    # Must actually look like a bar.
    if length < 30 or thickness < 1 or thickness > BUS_BAR_THICK_MAX + 4:
        return None

    return {
        'axis':      axis,
        'line':      int(line),
        'extent':    [int(extent[0]), int(extent[1])],
        'length':    int(length),
        'thickness': int(thickness),
    }


# -----------------------------------------------------------------------------
# Union-Find
# -----------------------------------------------------------------------------
class UnionFind:
    def __init__(self) -> None:
        self.parent: Dict[Any, Any] = {}

    def add(self, x: Any) -> None:
        self.parent.setdefault(x, x)

    def find(self, x: Any) -> Any:
        self.add(x)
        root = x
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[x] != root:
            nxt = self.parent[x]
            self.parent[x] = root
            x = nxt
        return root

    def union(self, a: Any, b: Any) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra

    def groups(self) -> Dict[Any, List[Any]]:
        out: Dict[Any, List[Any]] = defaultdict(list)
        for k in list(self.parent):
            out[self.find(k)].append(k)
        return out


# -----------------------------------------------------------------------------
# Node construction
# -----------------------------------------------------------------------------
def _node_seed(seed_id: str) -> str:
    return f'SEED::{seed_id}'


def _node_event(seg_idx: int, ev_idx: int) -> str:
    return f'EV::{seg_idx}::{ev_idx}'


def _node_bus(axis: str, line: int, cluster_idx: int) -> str:
    return f'BUS::{axis}::{line}::{cluster_idx}'


def _node_dot(cluster_idx: int) -> str:
    return f'DOT::{cluster_idx}'


# -----------------------------------------------------------------------------
# Main mapping routine
# -----------------------------------------------------------------------------
def _build_seed_grid(segments: List[Dict[str, Any]], cell: int = 32
                     ) -> Dict[Tuple[int, int], List[int]]:
    """Grid lookup: (gx, gy) cell → list of segment indices whose seed
    position falls in that cell. Used to cheaply find seeds near any path
    point."""
    grid: Dict[Tuple[int, int], List[int]] = defaultdict(list)
    for si, seg in enumerate(segments):
        sx, sy = seg['seed_pos']
        grid[(sx // cell, sy // cell)].append(si)
    return grid


def _nearby_seeds(grid: Dict[Tuple[int, int], List[int]],
                  segments: List[Dict[str, Any]],
                  x: int, y: int, radius: int, cell: int = 32,
                  exclude_seg: Optional[int] = None) -> List[int]:
    """Return segment indices whose seed position is within radius of (x, y)."""
    r2 = radius * radius
    hits: List[int] = []
    gx, gy = x // cell, y // cell
    span = radius // cell + 1
    for dgx in range(-span, span + 1):
        for dgy in range(-span, span + 1):
            for si in grid.get((gx + dgx, gy + dgy), ()):
                if si == exclude_seg:
                    continue
                sx, sy = segments[si]['seed_pos']
                if (sx - x)**2 + (sy - y)**2 <= r2:
                    hits.append(si)
    return hits


def _attach_seeds_to_path(segments: List[Dict[str, Any]],
                          grid: Dict[Tuple[int, int], List[int]],
                          sample_stride: int = 5,
                          radius: int = SEED_PROX_PX
                          ) -> List[List[Dict[str, Any]]]:
    """For each segment, walk its path and record any OTHER seed whose
    start position lies within `radius` of the path.

    Returns a list (parallel to segments) of attachment records:
        [{'seed_id': ..., 'at_xy': [x, y], 'position': 'start'|'middle'|'end'}]
    The attachment tells us: this wire passes through that seed's location.
    """
    attachments: List[List[Dict[str, Any]]] = []
    for si, seg in enumerate(segments):
        flat_path: List[Tuple[int, int]] = []
        for sub in seg['sub_paths']:
            for p in sub:
                flat_path.append((int(p[0]), int(p[1])))
        if not flat_path:
            attachments.append([])
            continue
        seen: Dict[int, Dict[str, Any]] = {}  # other_si → record
        total = len(flat_path)
        for idx, (px, py) in enumerate(flat_path):
            if idx % sample_stride and idx != total - 1:
                continue
            for other_si in _nearby_seeds(
                    grid, segments, px, py, radius, exclude_seg=si):
                rec = seen.get(other_si)
                if rec is None:
                    pos = ('end' if idx == total - 1
                           else 'start' if idx == 0
                           else 'middle')
                    seen[other_si] = {
                        'seed_id':  segments[other_si]['seed_id'],
                        'at_xy':    [px, py],
                        'position': pos,
                        'path_idx': idx,
                    }
                else:
                    # Already seen — promote to 'end' if later occurrence
                    # is the last path point.
                    if idx == total - 1:
                        rec['position'] = 'end'
                        rec['path_idx'] = idx
                        rec['at_xy']    = [px, py]
        attachments.append(list(seen.values()))
    return attachments


def build_nets(segments_data: Dict[str, Any]
               ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    """
    Returns (nets, enriched_segments, debug_info).
    """
    segments = segments_data['segments']
    image_path = segments_data['image']
    binary = _binary_from_image(image_path)

    uf = UnionFind()

    # 0. Seed spatial index + path-to-seed attachments
    # ---------------------------------------------------------------------
    seed_grid = _build_seed_grid(segments)
    path_attachments = _attach_seeds_to_path(segments, seed_grid)

    # 1. Seed nodes + intra-segment unions
    # ---------------------------------------------------------------------
    # Each seed_id is a node. Every positioned event becomes a node too.
    # Every node in one segment is unioned (one trace = one wire = one net).

    # Flat event records: (seg_idx, ev_idx, type, x, y, raw_event)
    located_events: List[Dict[str, Any]] = []
    seed_of_seg: List[str] = []
    for si, seg in enumerate(segments):
        seed_node = _node_seed(seg['seed_id'])
        seed_of_seg.append(seed_node)
        uf.add(seed_node)
        for ei, ev in enumerate(seg['events']):
            if ev['type'] not in LOCATED_EVENT_TYPES:
                continue
            if 'x' not in ev or 'y' not in ev:
                continue
            node = _node_event(si, ei)
            uf.add(node)
            uf.union(seed_node, node)
            located_events.append({
                'seg_idx':  si,
                'ev_idx':   ei,
                'type':     ev['type'],
                'x':        int(ev['x']),
                'y':        int(ev['y']),
                'raw':      ev,
                'node':     node,
                'seed_id':  seg['seed_id'],
            })

    # 1b. Path-attachment unions
    # ---------------------------------------------------------------------
    # If segment A's path runs through (or ends at) segment B's seed
    # position, A and B are on the same net.
    for si, attachments in enumerate(path_attachments):
        src_node = _node_seed(segments[si]['seed_id'])
        for att in attachments:
            dst_node = _node_seed(att['seed_id'])
            uf.union(src_node, dst_node)

    # 2. Bus clustering
    # ---------------------------------------------------------------------
    # For each T_terminate event, derive (axis, line, extent). Then group
    # signatures by axis + quantized line. Within a group, if along-axis
    # extents overlap (or are within BUS_GAP_TOL), union everything in
    # that group.
    bus_signatures: List[Optional[Dict[str, Any]]] = [None] * len(located_events)
    t_term_idxs = [i for i, e in enumerate(located_events)
                   if e['type'] == 'T_terminate']
    for i in t_term_idxs:
        e = located_events[i]
        sig = derive_bus_signature(binary, e['x'], e['y'])
        bus_signatures[i] = sig

    # Group by (axis, rounded line)
    bus_groups: Dict[Tuple[str, int], List[int]] = defaultdict(list)
    for i in t_term_idxs:
        sig = bus_signatures[i]
        if sig is None:
            continue
        key = (sig['axis'], round(sig['line'] / BUS_LINE_TOL) * BUS_LINE_TOL)
        bus_groups[key].append(i)

    # Merge adjacent quantized bins too (line 2620 and 2616 with tol=6 →
    # different keys but same bar). Sort keys by axis+line, then merge
    # neighbors whose lines are within BUS_LINE_TOL.
    merged_bus_groups: List[List[int]] = []
    keys_sorted = sorted(bus_groups.keys())
    i_ = 0
    while i_ < len(keys_sorted):
        ax, ln = keys_sorted[i_]
        members = list(bus_groups[(ax, ln)])
        j_ = i_ + 1
        while j_ < len(keys_sorted):
            ax2, ln2 = keys_sorted[j_]
            if ax2 != ax or ln2 - ln > BUS_LINE_TOL:
                break
            members.extend(bus_groups[(ax2, ln2)])
            ln = ln2
            j_ += 1
        merged_bus_groups.append(members)
        i_ = j_

    bus_cluster_for_event: Dict[int, int] = {}
    bus_cluster_info: List[Dict[str, Any]] = []
    for cluster_idx, members in enumerate(merged_bus_groups):
        # Split the group by along-axis overlap — two T_terminates on the
        # same line but with non-overlapping extents are *different* bars.
        # We'll do simple interval merging.
        segs_meta = []
        for mi in members:
            sig = bus_signatures[mi]
            if sig is None:
                continue
            lo, hi = sig['extent']
            segs_meta.append((lo, hi, mi, sig))
        segs_meta.sort()
        sub_groups: List[List[Tuple[int, int, int, Dict[str, Any]]]] = []
        for entry in segs_meta:
            if not sub_groups:
                sub_groups.append([entry])
                continue
            last = sub_groups[-1]
            last_hi = max(e_[1] for e_ in last)
            last_lo = min(e_[0] for e_ in last)
            if entry[0] - last_hi <= BUS_GAP_TOL and entry[1] - last_lo > 0:
                sub_groups[-1].append(entry)
            else:
                sub_groups.append([entry])
        for sub in sub_groups:
            sub_idx = len(bus_cluster_info)
            axis = sub[0][3]['axis']
            line = int(np.mean([s_[3]['line'] for s_ in sub]))
            lo = min(s_[0] for s_ in sub)
            hi = max(s_[1] for s_ in sub)
            bus_node = _node_bus(axis, line, sub_idx)
            uf.add(bus_node)
            for entry in sub:
                mi = entry[2]
                ev_node = located_events[mi]['node']
                uf.union(bus_node, ev_node)
                bus_cluster_for_event[mi] = sub_idx
            bus_cluster_info.append({
                'cluster_idx':  sub_idx,
                'axis':         axis,
                'line':         line,
                'extent':       [lo, hi],
                'length':       hi - lo,
                'node':         bus_node,
                'member_evs':   [e_[2] for e_ in sub],
            })

    # 3. Dot clustering
    # ---------------------------------------------------------------------
    # Group dot events by proximity.
    dot_idxs = [i for i, e in enumerate(located_events) if e['type'] == 'dot']
    dot_cluster_for_event: Dict[int, int] = {}
    dot_cluster_info: List[Dict[str, Any]] = []
    used = [False] * len(dot_idxs)
    for a in range(len(dot_idxs)):
        if used[a]:
            continue
        cluster = [dot_idxs[a]]
        used[a] = True
        ax_, ay_ = located_events[dot_idxs[a]]['x'], located_events[dot_idxs[a]]['y']
        for b in range(a + 1, len(dot_idxs)):
            if used[b]:
                continue
            bx_, by_ = located_events[dot_idxs[b]]['x'], located_events[dot_idxs[b]]['y']
            if (ax_ - bx_)**2 + (ay_ - by_)**2 <= DOT_RADIUS_PX**2:
                cluster.append(dot_idxs[b])
                used[b] = True
        if not cluster:
            continue
        sub_idx = len(dot_cluster_info)
        cx_ = int(np.mean([located_events[i]['x'] for i in cluster]))
        cy_ = int(np.mean([located_events[i]['y'] for i in cluster]))
        dot_node = _node_dot(sub_idx)
        uf.add(dot_node)
        for mi in cluster:
            uf.union(dot_node, located_events[mi]['node'])
            dot_cluster_for_event[mi] = sub_idx
        dot_cluster_info.append({
            'cluster_idx': sub_idx,
            'x': cx_, 'y': cy_,
            'node': dot_node,
            'member_evs': cluster,
        })

    # 4. Proximity clustering for dead_end / stub_end / diagonal
    # ---------------------------------------------------------------------
    # Two traces of the same wire that ended near each other with no bus
    # get stitched here. Small radius so we don't over-union.
    prox_idxs = [i for i, e in enumerate(located_events)
                 if e['type'] in ('dead_end', 'stub_end', 'diagonal')]
    used2 = [False] * len(prox_idxs)
    for a in range(len(prox_idxs)):
        if used2[a]:
            continue
        used2[a] = True
        ev_a = located_events[prox_idxs[a]]
        ax_, ay_ = ev_a['x'], ev_a['y']
        for b in range(a + 1, len(prox_idxs)):
            if used2[b]:
                continue
            ev_b = located_events[prox_idxs[b]]
            # Same segment — already unioned.
            if ev_a['seg_idx'] == ev_b['seg_idx']:
                continue
            bx_, by_ = ev_b['x'], ev_b['y']
            if (ax_ - bx_)**2 + (ay_ - by_)**2 <= PROX_DEAD_PX**2:
                uf.union(ev_a['node'], ev_b['node'])
                used2[b] = True

    # 5. Enriched per-segment records
    # ---------------------------------------------------------------------
    # For each segment, pull out:
    #   start:       the seed itself
    #   end:         the terminal event (T_terminate / dead_end / ...),
    #                optionally linked to another seed it landed on
    #   junctions:   dot events mid-path + any seeds the path ran through
    enriched_segments: List[Dict[str, Any]] = []
    for si, seg in enumerate(segments):
        positioned = [ev for ev in seg['events']
                      if ev['type'] in LOCATED_EVENT_TYPES
                      and 'x' in ev and 'y' in ev]
        terminal = None
        for ev in reversed(seg['events']):
            if ev['type'] in TERMINAL_EVENT_TYPES and 'x' in ev and 'y' in ev:
                terminal = ev
                break
        if terminal is None and positioned:
            terminal = positioned[-1]

        atts = path_attachments[si]
        # classify: seeds reached at end vs mid-path
        end_seed_ids = [a['seed_id'] for a in atts if a['position'] == 'end']
        mid_seed_ids = [a['seed_id'] for a in atts if a['position'] != 'end']

        end_record: Dict[str, Any] = {}
        if terminal is not None:
            end_record = {
                'type':      terminal['type'],
                'x':         int(terminal['x']),
                'y':         int(terminal['y']),
            }
            if terminal['type'] == 'T_terminate':
                # Try to associate with a bus cluster
                for li, ev in enumerate(located_events):
                    if (ev['seg_idx'] == si and ev['type'] == 'T_terminate'
                            and ev['x'] == int(terminal['x'])
                            and ev['y'] == int(terminal['y'])):
                        bi = bus_cluster_for_event.get(li)
                        if bi is not None:
                            b = bus_cluster_info[bi]
                            end_record['bus'] = {
                                'axis':   b['axis'],
                                'line':   b['line'],
                                'extent': b['extent'],
                                'cluster_idx': bi,
                            }
                        break
            if end_seed_ids:
                end_record['on_seeds'] = end_seed_ids

        junctions: List[Dict[str, Any]] = []
        for ev in seg['events']:
            if ev['type'] in JUNCTION_EVENT_TYPES and 'x' in ev and 'y' in ev:
                junc = {
                    'type': ev['type'],
                    'x':    int(ev['x']),
                    'y':    int(ev['y']),
                }
                # Associate dots with their cluster
                if ev['type'] == 'dot':
                    for li, ee in enumerate(located_events):
                        if (ee['seg_idx'] == si and ee['type'] == 'dot'
                                and ee['x'] == int(ev['x'])
                                and ee['y'] == int(ev['y'])):
                            ci = dot_cluster_for_event.get(li)
                            if ci is not None:
                                junc['dot_cluster_idx'] = ci
                            break
                junctions.append(junc)
        # seeds the path passed through (mid-path) count as junctions too
        for mid in mid_seed_ids:
            # find the attachment record for position info
            rec = next((a for a in atts if a['seed_id'] == mid), None)
            if rec is None:
                continue
            junctions.append({
                'type':    'through_seed',
                'x':       int(rec['at_xy'][0]),
                'y':       int(rec['at_xy'][1]),
                'seed_id': mid,
            })

        enriched_segments.append({
            'seed_id':   seg['seed_id'],
            'kind':      seg.get('kind'),
            'start': {
                'x':       int(seg['seed_pos'][0]),
                'y':       int(seg['seed_pos'][1]),
                'seed_id': seg['seed_id'],
                'dir':     seg.get('seed_dir'),
            },
            'end':        end_record,
            'junctions':  junctions,
            'passes_through_seeds': mid_seed_ids,
            'ends_on_seeds':        end_seed_ids,
        })

    # 6. Collect nets
    # ---------------------------------------------------------------------
    groups = uf.groups()

    nets: List[Dict[str, Any]] = []
    net_id = 0
    for root, members in groups.items():
        seeds = [m[len('SEED::'):] for m in members if m.startswith('SEED::')]
        buses = []
        dots = []
        for m in members:
            if m.startswith('BUS::'):
                for b in bus_cluster_info:
                    if b['node'] == m:
                        buses.append({'axis': b['axis'], 'line': b['line'],
                                      'extent': b['extent']})
                        break
            elif m.startswith('DOT::'):
                for d in dot_cluster_info:
                    if d['node'] == m:
                        dots.append({'x': d['x'], 'y': d['y']})
                        break
        # Skip trivial nets with no seeds at all (pure cluster-only roots)
        if not seeds:
            continue
        nets.append({
            'net_id':     net_id,
            'seed_ids':   sorted(seeds),
            'buses':      buses,
            'dots':       dots,
            'node_count': len(members),
        })
        net_id += 1

    # Sort: biggest first, makes scanning the output easier.
    nets.sort(key=lambda n: (-len(n['seed_ids']), n['net_id']))
    for i, n in enumerate(nets):
        n['net_id'] = i

    debug = {
        'n_segments':         len(segments),
        'n_located_events':   len(located_events),
        'n_bus_clusters':     len(bus_cluster_info),
        'n_dot_clusters':     len(dot_cluster_info),
        'bus_clusters':       bus_cluster_info,
        'dot_clusters':       dot_cluster_info,
    }
    return nets, enriched_segments, debug


# -----------------------------------------------------------------------------
# Visualization
# -----------------------------------------------------------------------------
def _net_color(net_id: int) -> Tuple[int, int, int]:
    # Distinct colors — golden-angle hue cycle
    hue = (net_id * 47) % 180
    hsv = np.uint8([[[hue, 220, 255]]])
    bgr = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)[0, 0]
    return int(bgr[0]), int(bgr[1]), int(bgr[2])


def render_nets(segments_data: Dict[str, Any], nets: List[Dict[str, Any]],
                out_path: str) -> None:
    img = cv2.imread(segments_data['image'])
    if img is None:
        return
    vis = img.copy()

    # Map seed_id → net_id
    seed_to_net = {}
    for n in nets:
        for s in n['seed_ids']:
            seed_to_net[s] = n['net_id']

    for seg in segments_data['segments']:
        nid = seed_to_net.get(seg['seed_id'])
        if nid is None:
            continue
        color = _net_color(nid)
        for sub in seg['sub_paths']:
            for j in range(len(sub) - 1):
                p1 = tuple(sub[j])
                p2 = tuple(sub[j + 1])
                cv2.line(vis, p1, p2, color, 3)
        sx, sy = seg['seed_pos']
        cv2.circle(vis, (sx, sy), 8, color, -1)
        cv2.circle(vis, (sx, sy), 8, (0, 0, 0), 1)

    # Annotate buses
    for n in nets:
        color = _net_color(n['net_id'])
        for b in n['buses']:
            if b['axis'] == 'H':
                cv2.line(vis, (b['extent'][0], b['line']),
                         (b['extent'][1], b['line']), color, 2)
            else:
                cv2.line(vis, (b['line'], b['extent'][0]),
                         (b['line'], b['extent'][1]), color, 2)
        for d in n['dots']:
            cv2.circle(vis, (d['x'], d['y']), 10, color, 2)

    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(out_path, vis)


# -----------------------------------------------------------------------------
# CLI
# -----------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('--segments', required=True,
                    help='segments.json from trace_all_templates.py')
    ap.add_argument('--nets',     required=True,
                    help='output nets.json')
    ap.add_argument('--render',
                    help='optional path for a net-coloured PNG')
    ap.add_argument('--enriched',
                    help='optional path for enriched per-segment JSON '
                         '(start/end/junctions + seed attachments)')
    args = ap.parse_args()

    with open(args.segments) as f:
        data = json.load(f)

    # If the image path in segments.json is stale, allow lookup relative
    # to the segments.json location too.
    if not os.path.exists(data['image']):
        sibling = Path(args.segments).parent / Path(data['image']).name
        if sibling.exists():
            data['image'] = str(sibling)

    nets, enriched_segments, debug = build_nets(data)

    Path(args.nets).parent.mkdir(parents=True, exist_ok=True)
    with open(args.nets, 'w') as f:
        json.dump({
            'image':        data['image'],
            'n_segments':   debug['n_segments'],
            'n_nets':       len(nets),
            'n_buses':      debug['n_bus_clusters'],
            'n_dots':       debug['n_dot_clusters'],
            'nets':         nets,
        }, f, indent=2)
    print(f'{len(nets)} nets  |  {debug["n_bus_clusters"]} buses  |  '
          f'{debug["n_dot_clusters"]} dots  →  {args.nets}')

    # Default enriched output alongside nets.json if not explicitly set.
    enriched_path = args.enriched or str(
        Path(args.nets).with_name('segments_enriched.json'))
    with open(enriched_path, 'w') as f:
        json.dump({
            'image':    data['image'],
            'segments': enriched_segments,
        }, f, indent=2)
    n_through = sum(1 for s in enriched_segments if s['passes_through_seeds'])
    n_ends_on = sum(1 for s in enriched_segments if s['ends_on_seeds'])
    print(f'Enriched segments → {enriched_path}  '
          f'({n_ends_on} end-on-seed, {n_through} pass-through-seed)')

    # Top 10 nets by seed count
    print('\nTop nets by seed count:')
    print(f'{"net":>4s}  {"seeds":>5s}  {"buses":>5s}  {"dots":>4s}  members')
    for n in nets[:15]:
        sample = ','.join(n['seed_ids'][:4])
        if len(n['seed_ids']) > 4:
            sample += f' +{len(n["seed_ids"]) - 4}'
        print(f'{n["net_id"]:>4d}  {len(n["seed_ids"]):>5d}  '
              f'{len(n["buses"]):>5d}  {len(n["dots"]):>4d}  {sample}')

    if args.render:
        render_nets(data, nets, args.render)
        print(f'Rendered: {args.render}')


if __name__ == '__main__':
    main()
