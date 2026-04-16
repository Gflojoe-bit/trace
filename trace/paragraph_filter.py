"""
Paragraph Filter — splits Google Vision paragraphs into tight sub-paragraphs
using the word-level glyph detections for pixel-accurate bounding boxes.

Uses BOTH datasets from the same Google Vision call:
  - paragraphs[]   logical groupings (fullTextAnnotation)
  - detections[]   pixel-accurate word glyph boxes (textAnnotations)

Split rules applied in order:

  Rule A  SPLIT_AT_EQUALS
    Any '=' with content before it starts a new sub-paragraph.
    Handles doubled cross-refs ('=71/106.2=71/106.2'), wire-label to
    cross-ref boundaries ('10HTR1PE=41/109.4'), and any other mid-
    paragraph '=' occurrence.

  Rule B  SPLIT_CROSSREF_TAIL
    Paragraph starts with '=<known-section>/<digits>(.<digits>)?' and
    has words after the cross-ref pattern — split into [cross-ref] +
    [tail]  (e.g. '=61/33.3L2-10PM1' -> '=61/33.3' + 'L2-10PM1').

  Rule G  SPLIT_DECIMAL_TAIL
    Cross-ref format is =XX/YY[.x][.x] where YY is 1+ digits and each
    optional decimal segment is exactly ONE digit. Up to TWO '.x'
    segments are allowed (amended schematics legitimately use YY.Z.W
    addresses). Anything past that is tail and gets split.
    Valid:    4.1, 4.1.2, 33.3, 106.2
    Split:    4.1.2.3 -> 4.1.2 + .3
              4.22    -> 4.2 + 2
              4.22.2  -> 4.2 + 2.2
    The multi-decimal token is a single glyph from Google Vision;
    its bbox is split proportionally by character count.

  Rule F  SPLIT_DIGIT_GROUPS
    If every word is a pure integer and the measured gap between
    consecutive glyphs along the reading axis exceeds the threshold,
    split at that gap. Data-measured threshold of 50 px at 500 DPI.

Priority: '=' wins over '/'. We do not split at '/' yet — no cases
on sheet 101 benefit and common specs ('4160V3PHASE/60Hz') would be
wrongly split.
"""

import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple


# Default data-driven threshold — measured on sheet 101 all-digit
# paragraphs (real gaps 67-79 px) with safe buffer of 17 px.
DEFAULT_DIGIT_GAP_THRESHOLD_PX = 50


def load_glossary(knowledge_path: str) -> Tuple[Set[str], Set[str]]:
    """Load section and location sets from trace_knowledge.json."""
    with open(knowledge_path) as f:
        k = json.load(f)
    sections = set(k.get("system_groups", {}).keys())
    locations = set(k.get("locations", {}).keys())
    return sections, locations


def words_inside_paragraph(detections: List[Dict], para: Dict) -> List[Dict]:
    """Return word-level detections whose center lies inside the paragraph bbox."""
    x1, y1 = para["x"], para["y"]
    x2, y2 = x1 + para["width"], y1 + para["height"]
    out = []
    for d in detections:
        cx = d["x"] + d["width"] // 2
        cy = d["y"] + d["height"] // 2
        if x1 <= cx <= x2 and y1 <= cy <= y2:
            out.append(d)
    return out


def compute_sub_bbox(glyphs: List[Dict]) -> Optional[Tuple[int, int, int, int]]:
    """Tight bbox covering a list of glyph detections. Returns (x, y, w, h)."""
    if not glyphs:
        return None
    x1 = min(g["x"] for g in glyphs)
    y1 = min(g["y"] for g in glyphs)
    x2 = max(g["x"] + g["width"] for g in glyphs)
    y2 = max(g["y"] + g["height"] for g in glyphs)
    return x1, y1, x2 - x1, y2 - y1


def match_words_to_groups(groups: List[List[str]], candidates: List[Dict]
                          ) -> List[List[Dict]]:
    """Assign candidate glyphs to their respective group by text match in
    reading order. Returns a list of glyph lists, one per group."""
    flat_words = [w for g in groups for w in g]
    candidates = list(candidates)
    matched = []
    idx = 0
    for w in flat_words:
        found = None
        for i in range(idx, len(candidates)):
            if candidates[i]["text"] == w:
                found = i
                break
        if found is None:
            for i in range(len(candidates)):
                if candidates[i]["text"] == w:
                    found = i
                    break
        if found is None:
            matched.append(None)
        else:
            matched.append(candidates.pop(found))
            idx = 0

    out = []
    i = 0
    for g in groups:
        group_glyphs = matched[i:i + len(g)]
        out.append([m for m in group_glyphs if m is not None])
        i += len(g)
    return out


def find_crossref_end(words: List[str], sections: Set[str]) -> Optional[int]:
    """Index of first word after a leading =<section>/<digits>(.<digits>)?
    cross-ref pattern, or None if the words don't start with one."""
    if len(words) < 2 or words[0] != "=":
        return None
    if not words[1].isdigit() or f"={words[1]}" not in sections:
        return None
    i = 2
    if i < len(words) and words[i] == "/":
        i += 1
        if i < len(words) and re.match(r"^\d+(?:\.\d+)*$", words[i]):
            i += 1
    if i < len(words) and words[i] == "-":
        if i + 1 < len(words):
            i += 2
    return i


def split_by_rules(words: List[str], sections: Set[str]
                   ) -> Tuple[List[List[str]], Optional[str]]:
    """Apply Rules A and B to a word list. Returns (groups, rule_name)."""
    # Rule A: split at any '=' with content before it
    groups_a = []
    current = []
    for w in words:
        if w == "=" and current:
            groups_a.append(current)
            current = []
        current.append(w)
    if current:
        groups_a.append(current)
    if len(groups_a) > 1:
        return groups_a, "A"

    # Rule B: starts with cross-ref, has trailing words
    end = find_crossref_end(words, sections)
    if end is not None and end < len(words):
        return [words[:end], words[end:]], "B"

    return [words], None


def split_decimal_tail(para: Dict, detections: List[Dict],
                       sections: Set[str]) -> Tuple[
                           Optional[List[List[str]]], Optional[List[List[Dict]]]]:
    """Rule G: split =<section>/<token> when <token> exceeds YY[.x][.x]
    format. Returns (groups, per_group_glyphs) or (None, None)."""
    words = para.get("words", [])
    if len(words) != 4:
        return None, None
    if words[0] != "=":
        return None, None
    if not words[1].isdigit() or f"={words[1]}" not in sections:
        return None, None
    if words[2] != "/":
        return None, None

    last = words[3]
    # Walk: YY (leading digits), then up to 2 '.singledigit' segments
    i = 0
    while i < len(last) and last[i].isdigit():
        i += 1
    if i == 0:
        return None, None
    for _ in range(2):
        if i + 1 < len(last) and last[i] == "." and last[i + 1].isdigit():
            i += 2
        else:
            break
    if i >= len(last):
        return None, None  # No tail — valid cross-ref as-is

    head_text = last[:i]
    tail_text = last[i:]

    # Find the glyph that matches `last`
    candidates = words_inside_paragraph(detections, para)
    last_glyph = None
    for g in candidates:
        if g["text"] == last:
            last_glyph = g
            break
    if last_glyph is None:
        return None, None

    # Split the single glyph bbox proportionally by character count
    total_chars = len(last)
    head_chars = len(head_text)
    orientation = "vertical" if para["height"] > para["width"] * 2 else "horizontal"

    if orientation == "vertical":
        total_h = last_glyph["height"]
        head_h = total_h * head_chars // total_chars
        tail_h = total_h - head_h
        # Bottom-to-top reading: head at bottom (higher y), tail at top
        head_glyph = {"text": head_text, "x": last_glyph["x"],
                      "y": last_glyph["y"] + tail_h,
                      "width": last_glyph["width"], "height": head_h}
        tail_glyph = {"text": tail_text, "x": last_glyph["x"],
                      "y": last_glyph["y"],
                      "width": last_glyph["width"], "height": tail_h}
    else:
        total_w = last_glyph["width"]
        head_w = total_w * head_chars // total_chars
        tail_w = total_w - head_w
        head_glyph = {"text": head_text, "x": last_glyph["x"],
                      "y": last_glyph["y"], "width": head_w,
                      "height": last_glyph["height"]}
        tail_glyph = {"text": tail_text, "x": last_glyph["x"] + head_w,
                      "y": last_glyph["y"], "width": tail_w,
                      "height": last_glyph["height"]}

    other_glyphs = [g for g in candidates if g is not last_glyph]
    if orientation == "vertical":
        other_glyphs.sort(key=lambda g: -g["y"])
    else:
        other_glyphs.sort(key=lambda g: g["x"])

    return (
        [words[:3] + [head_text], [tail_text]],
        [other_glyphs + [head_glyph], [tail_glyph]],
    )


def split_digit_groups(para: Dict, detections: List[Dict],
                       threshold: int) -> Tuple[
                           Optional[List[List[str]]], Optional[List[List[Dict]]]]:
    """Rule F: split all-digit paragraphs at glyph gaps over threshold."""
    words = para.get("words", [])
    if not words or not all(w.isdigit() for w in words):
        return None, None
    if len(words) < 2:
        return None, None

    glyphs = words_inside_paragraph(detections, para)
    if len(glyphs) < 2:
        return None, None

    orientation = "vertical" if para["height"] > para["width"] * 2 else "horizontal"
    if orientation == "horizontal":
        glyphs.sort(key=lambda g: g["x"])
    else:
        glyphs.sort(key=lambda g: g["y"])

    groups = [[glyphs[0]]]
    for i in range(1, len(glyphs)):
        prev, curr = glyphs[i - 1], glyphs[i]
        if orientation == "horizontal":
            gap = curr["x"] - (prev["x"] + prev["width"])
        else:
            gap = curr["y"] - (prev["y"] + prev["height"])
        if gap > threshold:
            groups.append([curr])
        else:
            groups[-1].append(curr)

    if len(groups) == 1:
        return None, None

    word_groups = [[g["text"] for g in grp] for grp in groups]
    return word_groups, groups


def apply_filter(paragraphs: List[Dict], detections: List[Dict],
                 sections: Set[str],
                 digit_gap_threshold: int = DEFAULT_DIGIT_GAP_THRESHOLD_PX
                 ) -> List[Dict]:
    """Apply all split rules to the paragraph list.

    Returns a new list of filtered paragraphs. Each entry has the
    standard paragraph fields (text_nospace, text_joined, words,
    x, y, width, height, orientation) plus:
      - origin_idx : index into the original paragraph list
      - sub_idx    : 0 for unchanged, 0..N for splits
      - rule       : '', 'A', 'B', 'F', or 'G'
      - tight      : True if bbox came from glyph detections
    """
    out = []

    for orig_idx, p in enumerate(paragraphs):
        words = p.get("words", [])
        groups, rule = split_by_rules(words, sections)
        per_group_glyphs = None

        # Rule G — multi-decimal tail
        if len(groups) == 1:
            g_groups, g_glyphs = split_decimal_tail(p, detections, sections)
            if g_groups is not None:
                groups, per_group_glyphs = g_groups, g_glyphs
                rule = "G"

        # Rule F — pure-digit gap split
        if len(groups) == 1:
            f_groups, f_glyphs = split_digit_groups(
                p, detections, digit_gap_threshold
            )
            if f_groups is not None:
                groups, per_group_glyphs = f_groups, f_glyphs
                rule = "F"

        if len(groups) == 1:
            # Unchanged — pass through
            out.append({
                **p,
                "origin_idx": orig_idx,
                "sub_idx": 0,
                "rule": "",
                "tight": False,
            })
            continue

        # Split occurred — compute tight sub-bboxes
        if per_group_glyphs is None:
            candidates = words_inside_paragraph(detections, p)
            per_group_glyphs = match_words_to_groups(groups, candidates)

        for sub_idx, (group, glyphs) in enumerate(zip(groups, per_group_glyphs)):
            bbox = compute_sub_bbox(glyphs)
            if bbox is None:
                # Fallback — fraction of the original paragraph
                n = len(groups)
                frac_h = p["height"] // n
                bbox = (p["x"], p["y"] + sub_idx * frac_h, p["width"], frac_h)
                tight = False
            else:
                tight = True
            x, y, w, h = bbox

            text_nospace = "".join(group)
            text_joined = " ".join(group)
            orientation = "vertical" if h > w * 2 else "horizontal"

            out.append({
                "text_nospace": text_nospace,
                "text_joined": text_joined,
                "words": group,
                "word_count": len(group),
                "x": x,
                "y": y,
                "width": w,
                "height": h,
                "orientation": orientation,
                "origin_idx": orig_idx,
                "sub_idx": sub_idx,
                "rule": rule,
                "tight": tight,
            })

    return out
