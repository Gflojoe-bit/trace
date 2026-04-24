"""
Data-driven gap measurement for all-digit paragraphs on sheet 101.

Finds every paragraph whose words are all pure integers, then for each:
  1. Grabs the word-level glyph detections whose centers are inside
     the paragraph bbox.
  2. Determines orientation from the paragraph aspect ratio.
  3. Sorts glyphs in reading order (x ascending for horizontal,
     y ascending for vertical).
  4. Measures the gap between consecutive glyphs (end-of-prev to
     start-of-next) along the reading axis.

Prints a table per paragraph showing every gap, plus an aggregate
summary across all digit paragraphs so we can pick a threshold.

NO MUTATIONS. Read-only diagnostic.
"""

import json
import statistics
from pathlib import Path

SCHEMATIC_JSON = Path("pipeline_500dpi/10_page_1_schematic.json")


def words_inside(detections, para):
    x1, y1 = para["x"], para["y"]
    x2, y2 = x1 + para["width"], y1 + para["height"]
    out = []
    for d in detections:
        cx = d["x"] + d["width"] // 2
        cy = d["y"] + d["height"] // 2
        if x1 <= cx <= x2 and y1 <= cy <= y2:
            out.append(d)
    return out


def main():
    with open(SCHEMATIC_JSON) as f:
        data = json.load(f)
    paragraphs = data["paragraphs"]
    detections = data["detections"]

    # Find all-digit paragraphs (every word is pure integer)
    all_digit = []
    for idx, p in enumerate(paragraphs):
        words = p.get("words", [])
        if not words:
            continue
        if all(w.isdigit() for w in words):
            all_digit.append((idx, p))

    print(f"Found {len(all_digit)} all-digit paragraphs on sheet 101")
    print()

    all_gaps = []  # collect every gap across every paragraph

    for idx, p in all_digit:
        words = p.get("words", [])
        x, y, w, h = p["x"], p["y"], p["width"], p["height"]
        orientation = "vertical" if h > w * 2 else "horizontal"

        # Grab contained glyphs
        glyphs = words_inside(detections, p)
        # Sort in reading order
        if orientation == "horizontal":
            glyphs.sort(key=lambda g: g["x"])
        else:
            glyphs.sort(key=lambda g: g["y"])

        print(f"--- idx={idx}  paragraph '{p['text_nospace']}'  "
              f"words={words}  bbox=({x},{y},{w},{h})  "
              f"orient={orientation} ---")
        print(f"    glyphs found inside bbox: {len(glyphs)}")

        # Print glyph positions
        for i, g in enumerate(glyphs):
            print(f"      glyph[{i}] {g['text']!r:<8} "
                  f"x={g['x']:<5} y={g['y']:<5} "
                  f"w={g['width']:<4} h={g['height']:<4}")

        # Measure gaps
        if len(glyphs) >= 2:
            print(f"    gaps along {orientation[0]}-axis:")
            gaps = []
            for i in range(len(glyphs) - 1):
                a = glyphs[i]
                b = glyphs[i + 1]
                if orientation == "horizontal":
                    prev_end = a["x"] + a["width"]
                    next_start = b["x"]
                else:
                    prev_end = a["y"] + a["height"]
                    next_start = b["y"]
                gap = next_start - prev_end
                gaps.append(gap)
                print(f"      gap[{i}] between {a['text']!r} and {b['text']!r} = {gap} px")
            all_gaps.extend(gaps)
            # Paragraph-level stats
            print(f"    paragraph gap summary: "
                  f"min={min(gaps)} max={max(gaps)} "
                  f"median={statistics.median(gaps):.1f}")
        print()

    print("=" * 60)
    print("AGGREGATE across all digit paragraphs")
    if all_gaps:
        all_gaps_sorted = sorted(all_gaps)
        print(f"  total gaps measured: {len(all_gaps)}")
        print(f"  min: {min(all_gaps)} px")
        print(f"  max: {max(all_gaps)} px")
        print(f"  median: {statistics.median(all_gaps):.1f} px")
        print(f"  mean:   {statistics.mean(all_gaps):.1f} px")
        if len(all_gaps) > 1:
            print(f"  stdev:  {statistics.stdev(all_gaps):.1f} px")
        # Histogram buckets
        buckets = [
            ("0-10",   lambda g: 0 <= g <= 10),
            ("11-20",  lambda g: 11 <= g <= 20),
            ("21-40",  lambda g: 21 <= g <= 40),
            ("41-60",  lambda g: 41 <= g <= 60),
            ("61-100", lambda g: 61 <= g <= 100),
            ("101+",   lambda g: g > 100),
        ]
        print()
        print("  histogram:")
        for name, test in buckets:
            n = sum(1 for g in all_gaps if test(g))
            bar = "#" * n
            print(f"    {name:<8} {n:>3}  {bar}")


if __name__ == "__main__":
    main()
