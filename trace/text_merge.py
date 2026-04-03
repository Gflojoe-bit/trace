"""
Text Merge — Combines split OCR detections into complete tokens.

Google Vision OCR splits schematic references into separate fragments.
This module merges them back using font size matching and proximity rules.

Horizontal merge (same row, left-to-right):
  - "=" + "61" + "/" + "32.3" → "=61/32.3"
  - Tight X gap only (< 4px)
  - Same font size (bounding box height)

Vertical merge (same column, bottom-to-top):
  - Rotated cross-references read bottom-up: "=" "61" "/" "4.1.2" → "=61/4.1.2"
  - Same X column (within x_tolerance)
  - Tight Y gap between fragments
  - Text reads bottom-to-top (reversed Y order)
"""

from typing import Dict, List


# Characters that are fragment starters — always try to merge right
FRAGMENT_CHARS = {"=", "/", "+", "-"}


def merge_detections(detections: List[Dict],
                     y_tolerance: int = 8,
                     x_gap_max: int = 4,
                     height_tolerance: int = 5,
                     v_x_tolerance: int = 4,
                     v_y_gap_max: int = 10) -> List[Dict]:
    """
    Merge split OCR fragments into complete tokens.
    Handles both horizontal (same row) and vertical (same column) merges.

    Args:
        detections: List of detection dicts with text, x, y, width, height
        y_tolerance: Max Y difference for horizontal row grouping (pixels)
        x_gap_max: Max X gap for horizontal merge (pixels)
        height_tolerance: Max height diff for horizontal merge (same font size)
        v_x_tolerance: Max center-X difference for vertical column grouping (pixels)
        v_y_gap_max: Max Y gap for vertical merge (pixels)

    Returns:
        List of merged detection dicts
    """
    if not detections:
        return []

    # Step 1: Vertical merge first (bottom-to-top for rotated text)
    after_vertical = _merge_vertical(detections, v_x_tolerance, v_y_gap_max)

    # Step 2: Horizontal merge (left-to-right within rows)
    rows = _group_by_rows(after_vertical, y_tolerance)
    merged = []
    for row in rows:
        merged.extend(_merge_row(row, x_gap_max, height_tolerance))

    return merged


def _merge_vertical(detections: List[Dict],
                    x_tolerance: int = 10,
                    y_gap_max: int = 6) -> List[Dict]:
    """
    Merge vertically stacked fragments (rotated text).

    Vertical text on schematics reads bottom-to-top, so:
      "=" at Y=1264, "61" at Y=1246, "/" at Y=1236, "4.1.2" at Y=1199
    becomes "=61/4.1.2" when sorted bottom-up and merged.

    Only merges narrow detections in the same X column with small Y gaps.
    """
    if not detections:
        return []

    # Identify vertical candidates: narrow width, small text fragments
    # that could be parts of a rotated reference
    vertical = []
    horizontal = []

    for d in detections:
        w = d["width"]
        text = d["text"]
        # Vertical candidates: narrow (width < 25px) AND
        # is a fragment char or short text (digits, short words)
        is_fragment = text in FRAGMENT_CHARS
        is_short = len(text) <= 5
        is_narrow = w < 25

        if is_narrow and (is_fragment or is_short):
            vertical.append(d)
        else:
            horizontal.append(d)

    if not vertical:
        return detections

    # Group vertical candidates into columns by RMS center X
    # Formula: rms_cx = ((X1 + X2)^2 * 0.5) / 2
    # This amplifies small position differences ~2400x,
    # making it easier to separate refs from labels in the same column
    def _rms_cx(d):
        x1 = d["x"]
        x2 = d["x"] + d["width"]
        return ((x1 + x2) ** 2 * 0.5) / 2

    # Tolerance in RMS space: 3px midpoint diff ≈ 7400 RMS units
    rms_tolerance = x_tolerance * 2460

    v_sorted = sorted(vertical, key=_rms_cx)
    columns = []
    current_col = [v_sorted[0]]
    col_first_rms = _rms_cx(v_sorted[0])

    for det in v_sorted[1:]:
        det_rms = _rms_cx(det)

        # Compare to FIRST item in column (not running average)
        # This prevents mid-range items from pulling two groups together
        if abs(det_rms - col_first_rms) <= rms_tolerance:
            current_col.append(det)
        else:
            columns.append(current_col)
            current_col = [det]
            col_first_rms = det_rms

    if current_col:
        columns.append(current_col)

    # Merge vertical fragments using BOTH X column + Y gap
    # Sort all vertical candidates bottom-to-top (highest Y first)
    # For each fragment, look for a neighbor that passes both checks
    merged_vertical = _merge_vertical_combined(vertical, x_tolerance, y_gap_max)

    return horizontal + merged_vertical


def _merge_vertical_combined(detections: List[Dict],
                             x_tolerance: int,
                             y_gap_max: int) -> List[Dict]:
    """
    Merge vertical fragments using combined X column + Y gap check.

    Two fragments merge only when BOTH:
      1. Center X within x_tolerance (same column)
      2. Y gap within y_gap_max (touching/close)

    Processes bottom-to-top (decreasing Y) since vertical cross-references
    read bottom-up: = 61 / 4.1.2
    """
    if not detections:
        return []

    # RMS center for X column comparison
    def _rms_cx(d):
        x1 = d["x"]
        x2 = d["x"] + d["width"]
        return ((x1 + x2) ** 2 * 0.5) / 2

    rms_tol = x_tolerance * 2460

    # Sort bottom-to-top
    sorted_dets = sorted(detections, key=lambda d: -d["y"])
    used = [False] * len(sorted_dets)
    result = []

    for i, det in enumerate(sorted_dets):
        if used[i]:
            continue

        current = det.copy()
        used[i] = True

        # Keep trying to merge the next closest fragment above
        merged_any = True
        while merged_any:
            merged_any = False
            best_j = None
            best_gap = float("inf")

            for j, candidate in enumerate(sorted_dets):
                if used[j]:
                    continue

                # Check X: same column (RMS center)
                x_diff = abs(_rms_cx(current) - _rms_cx(candidate))
                if x_diff > rms_tol:
                    continue

                # Check Y: candidate must be ABOVE current (lower Y)
                # Gap = current top edge - candidate bottom edge
                cand_bottom = candidate["y"] + candidate["height"]
                gap = current["y"] - cand_bottom

                # Must be above (gap >= -2 allows slight overlap)
                # and within y_gap_max
                if gap < -2 or gap > y_gap_max:
                    continue

                # Must be a fragment char or pass merge rules
                if not _should_merge_vertical(current, candidate, y_gap_max):
                    continue

                # Pick the closest one
                if abs(gap) < best_gap:
                    best_gap = abs(gap)
                    best_j = j

            if best_j is not None:
                import re
                cand_text = sorted_dets[best_j]["text"]
                curr_text = current["text"]
                skip = False

                # STOP rule 1: next starts with letter after a reference
                if ("/" in curr_text or "=" in curr_text):
                    if cand_text and cand_text[0].isalpha():
                        skip = True

                # STOP rule 2: reference complete — digit.digit pattern
                # after / means ref address is done. Never merge past that.
                # e.g. =61/4.1.2 has /4.1.2 — that's digit.digit.digit, done
                #      =11/1.20  has /1.20  — that's digit.digit, done
                if "/" in curr_text:
                    after_slash = curr_text.split("/")[-1]
                    if re.match(r'^\d+\.\d+', after_slash):
                        skip = True

                if skip:
                    pass
                else:
                    used[best_j] = True
                    current = _merge_two_vertical(current, sorted_dets[best_j])
                    merged_any = True

        result.append(current)

    return result


def _split_at_y_gaps(col: List[Dict], y_gap_min: int) -> List[List[Dict]]:
    """
    Split a vertical column into sub-groups at Y gaps.

    Two strategies:
    1. Split at any gap > y_gap_min (absolute threshold)
    2. Split at the largest gap if it's significantly bigger than the
       average gap (relative threshold) — catches label/ref boundary
       even when gaps are small
    """
    col_sorted = sorted(col, key=lambda d: d["y"])

    if len(col_sorted) < 2:
        return [col_sorted]

    # Calculate all gaps
    gaps = []
    for i in range(len(col_sorted) - 1):
        prev_bottom = col_sorted[i]["y"] + col_sorted[i]["height"]
        gap = col_sorted[i + 1]["y"] - prev_bottom
        gaps.append((gap, i))

    # Strategy 1: split at absolute threshold
    split_indices = set()
    for gap, idx in gaps:
        if gap > y_gap_min:
            split_indices.add(idx)

    # Strategy 2: split at largest gap if it's 2x the median gap
    if gaps:
        sorted_gaps = sorted(gaps, key=lambda g: -g[0])
        largest_gap, largest_idx = sorted_gaps[0]
        median_gap = sorted(g[0] for g in gaps)[len(gaps) // 2]

        if largest_gap > median_gap * 2 and largest_gap > 3:
            split_indices.add(largest_idx)

    # Build groups from split points
    if not split_indices:
        return [col_sorted]

    groups = []
    current = [col_sorted[0]]
    for i in range(1, len(col_sorted)):
        if (i - 1) in split_indices:
            groups.append(current)
            current = [col_sorted[i]]
        else:
            current.append(col_sorted[i])
    if current:
        groups.append(current)

    return groups


def _should_merge_vertical(bottom: Dict, top: Dict, y_gap_max: int,
                           width_tolerance: int = 8) -> bool:
    """
    Decide if two vertically adjacent detections should merge.
    Bottom is lower on page (higher Y), top is higher (lower Y).

    For rotated text, WIDTH is the font size (not height).
    Only merge fragments with similar width.
    """
    bottom_text = bottom["text"]
    top_text = top["text"]

    # Check font size: width must be similar for rotated text
    if abs(bottom["width"] - top["width"]) > width_tolerance:
        return False

    # Check Y gap: top's bottom edge to bottom's top edge
    top_bottom_edge = top["y"] + top["height"]
    gap = bottom["y"] - top_bottom_edge

    if gap > y_gap_max:
        return False

    # At least one must be a fragment character
    if bottom_text in FRAGMENT_CHARS or top_text in FRAGMENT_CHARS:
        return True

    if bottom_text and bottom_text[-1] in FRAGMENT_CHARS:
        return True

    if top_text and top_text[0] in FRAGMENT_CHARS:
        return True

    # Digit/dot continuations
    if (bottom_text and top_text
            and (bottom_text[-1].isdigit() or bottom_text[-1] == ".")
            and (top_text[0].isdigit() or top_text[0] == ".")):
        return True

    # Overlapping
    if gap <= 0:
        return True

    return False


def _merge_two_vertical(bottom: Dict, top: Dict) -> Dict:
    """Merge two vertical detections. Bottom text comes first (bottom-to-top reading)."""
    new_x = min(bottom["x"], top["x"])
    new_y = min(bottom["y"], top["y"])
    new_x_end = max(bottom["x"] + bottom["width"], top["x"] + top["width"])
    new_y_end = max(bottom["y"] + bottom["height"], top["y"] + top["height"])

    return {
        "text": bottom["text"] + top["text"],
        "x": new_x,
        "y": new_y,
        "width": new_x_end - new_x,
        "height": new_y_end - new_y,
        "orientation": "vertical",
        "merged": True,
    }


def _group_by_rows(detections: List[Dict], y_tolerance: int) -> List[List[Dict]]:
    """Group detections into rows based on Y center position.
    Compares against row average center Y (not just first item)
    so gradual drift across a long row doesn't split fragments."""
    sorted_dets = sorted(detections, key=lambda d: d["y"])

    rows = []
    current_row = [sorted_dets[0]]
    row_cy_sum = sorted_dets[0]["y"] + sorted_dets[0]["height"] // 2

    for det in sorted_dets[1:]:
        det_cy = det["y"] + det["height"] // 2
        row_avg_cy = row_cy_sum / len(current_row)

        if abs(det_cy - row_avg_cy) <= y_tolerance:
            current_row.append(det)
            row_cy_sum += det_cy
        else:
            current_row.sort(key=lambda d: d["x"])
            rows.append(current_row)
            current_row = [det]
            row_cy_sum = det_cy

    if current_row:
        current_row.sort(key=lambda d: d["x"])
        rows.append(current_row)

    return rows


def _should_merge(left: Dict, right: Dict,
                  x_gap_max: int, height_tolerance: int) -> bool:
    """
    Decide if two adjacent detections should merge.

    Must pass ALL checks:
      1. Similar font size (height within tolerance)
      2. Tight X gap (nearly touching)
      3. At least one is a fragment character OR they form a known pattern
    """
    left_text = left["text"]
    right_text = right["text"]

    # Check 1: Similar font size
    if abs(left["height"] - right["height"]) > height_tolerance:
        return False

    # Check 2: Tight X gap
    left_end = left["x"] + left["width"]
    gap = right["x"] - left_end
    if gap > x_gap_max:
        return False

    # Check 3: Fragment pattern match
    # Special character on either side — always merge if gap is tight
    if left_text in FRAGMENT_CHARS or right_text in FRAGMENT_CHARS:
        return True

    # Left ends with a fragment char (e.g. "=" at end)
    if left_text and left_text[-1] in FRAGMENT_CHARS:
        return True

    # Right starts with a fragment char (e.g. "/" at start)
    if right_text and right_text[0] in FRAGMENT_CHARS:
        return True

    # Digit-to-digit with tiny gap (e.g. "32" + ".3")
    if (left_text and right_text
            and (left_text[-1].isdigit() or left_text[-1] == ".")
            and (right_text[0].isdigit() or right_text[0] == ".")):
        return True

    # Letter fragments that are clearly part of one word
    # Only if overlapping (gap <= 0)
    if gap <= 0:
        return True

    return False


def _merge_two(left: Dict, right: Dict) -> Dict:
    """Merge two detections — no space, direct concatenation."""
    new_x = min(left["x"], right["x"])
    new_y = min(left["y"], right["y"])
    new_x_end = max(left["x"] + left["width"], right["x"] + right["width"])
    new_y_end = max(left["y"] + left["height"], right["y"] + right["height"])

    return {
        "text": left["text"] + right["text"],
        "x": new_x,
        "y": new_y,
        "width": new_x_end - new_x,
        "height": new_y_end - new_y,
        "orientation": left.get("orientation", "horizontal"),
        "merged": True,
    }


def _merge_row(row: List[Dict], x_gap_max: int,
               height_tolerance: int) -> List[Dict]:
    """Merge fragments within a single row."""
    if len(row) <= 1:
        return [r.copy() for r in row]

    result = [row[0].copy()]

    for det in row[1:]:
        if _should_merge(result[-1], det, x_gap_max, height_tolerance):
            result[-1] = _merge_two(result[-1], det)
        else:
            result.append(det.copy())

    return result


def merge_and_summarize(detections: List[Dict],
                        y_tolerance: int = 8,
                        x_gap_max: int = 4,
                        height_tolerance: int = 5,
                        v_x_tolerance: int = 4,
                        v_y_gap_max: int = 10) -> Dict:
    """
    Merge detections and return summary stats.

    Returns:
        Dict with 'detections', 'original_count', 'merged_count', 'reduction_pct'
    """
    merged = merge_detections(detections, y_tolerance, x_gap_max, height_tolerance,
                              v_x_tolerance, v_y_gap_max)

    original = len(detections)
    after = len(merged)

    return {
        "detections": merged,
        "original_count": original,
        "merged_count": after,
        "reduction": original - after,
        "reduction_pct": round((1 - after / original) * 100, 1) if original > 0 else 0,
    }
