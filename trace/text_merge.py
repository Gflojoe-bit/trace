"""
Text Merge — Combines split OCR detections into complete tokens.

Google Vision OCR splits schematic references like =61/32.3 into
separate fragments: "=", "61", "/", "32.3". This module merges them
back using font size matching and tight proximity rules.

Merge rules:
  1. Only merge detections with similar height (same font size)
  2. Only merge when X gap is very tight (< 4px — nearly touching)
  3. Special character patterns:
     - "=" + digits + "/" + digits → cross-reference (=61/32.3)
     - "/" alone near digits → same-section reference (/102.3)
     - "-" + letters → component (-CB1)
     - "+" + letters → location (+MHI)
  4. Never merge across large gaps (separate words stay separate)
"""

from typing import Dict, List


# Characters that are fragment starters — always try to merge right
FRAGMENT_CHARS = {"=", "/", "+", "-"}


def merge_detections(detections: List[Dict],
                     y_tolerance: int = 8,
                     x_gap_max: int = 4,
                     height_tolerance: int = 5) -> List[Dict]:
    """
    Merge split OCR fragments into complete tokens.

    Args:
        detections: List of detection dicts with text, x, y, width, height
        y_tolerance: Max Y difference to consider same row (pixels)
        x_gap_max: Max X gap between fragments to merge (pixels)
        height_tolerance: Max height difference to merge (same font size)

    Returns:
        List of merged detection dicts
    """
    if not detections:
        return []

    # Step 1: Group into rows by Y position
    rows = _group_by_rows(detections, y_tolerance)

    # Step 2: Merge fragments within each row
    merged = []
    for row in rows:
        merged.extend(_merge_row(row, x_gap_max, height_tolerance))

    return merged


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
                        height_tolerance: int = 5) -> Dict:
    """
    Merge detections and return summary stats.

    Returns:
        Dict with 'detections', 'original_count', 'merged_count', 'reduction_pct'
    """
    merged = merge_detections(detections, y_tolerance, x_gap_max, height_tolerance)

    original = len(detections)
    after = len(merged)

    return {
        "detections": merged,
        "original_count": original,
        "merged_count": after,
        "reduction": original - after,
        "reduction_pct": round((1 - after / original) * 100, 1) if original > 0 else 0,
    }
