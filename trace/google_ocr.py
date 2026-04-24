"""
Google Cloud Vision OCR — Extracts text from title block images
Uses DOCUMENT_TEXT_DETECTION for accurate OCR on the RED zone (title block).
Cheap and fast — no AI reasoning needed, just text reading.
"""

import os
import re
import json
import base64
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import requests
import numpy as np
from PIL import Image


# Google Vision API endpoint
VISION_API_URL = "https://vision.googleapis.com/v1/images:annotate"


class GoogleOCR:
    """Reads text from title block images using Google Cloud Vision API"""

    def __init__(self, api_key: str = None):
        """
        Initialize with Google Cloud Vision API key.

        Args:
            api_key: API key (or set GOOGLE_VISION_API_KEY env var,
                     or put it in google_vision_api_key.py)
        """
        self.api_key = api_key or os.getenv("GOOGLE_VISION_API_KEY")

        # Fallback: try importing from config file
        if not self.api_key:
            try:
                from google_vision_api_key import GOOGLE_VISION_API_KEY
                self.api_key = GOOGLE_VISION_API_KEY
            except ImportError:
                pass

        if not self.api_key:
            print("⚠ No Google Vision API key found.")
            print("  Set GOOGLE_VISION_API_KEY env var or create google_vision_api_key.py")

    def is_available(self) -> bool:
        """Check if the API key is configured"""
        return bool(self.api_key)

    def extract_text(self, image_path: str) -> Optional[str]:
        """
        Extract all text from an image using Google Vision DOCUMENT_TEXT_DETECTION.

        Args:
            image_path: Path to the image file

        Returns:
            Full text string or None on error
        """
        if not self.api_key:
            return None

        # Read and encode image
        with open(image_path, "rb") as f:
            image_b64 = base64.b64encode(f.read()).decode("utf-8")

        # Build request
        request_body = {
            "requests": [
                {
                    "image": {"content": image_b64},
                    "features": [
                        {"type": "DOCUMENT_TEXT_DETECTION", "maxResults": 1}
                    ]
                }
            ]
        }

        # Call API
        url = f"{VISION_API_URL}?key={self.api_key}"
        response = requests.post(url, json=request_body)

        if response.status_code != 200:
            print(f"✗ Google Vision API error: {response.status_code}")
            return None

        result = response.json()

        # Get full text from first annotation
        annotations = result.get("responses", [{}])[0].get("textAnnotations", [])
        if not annotations:
            return ""

        return annotations[0].get("description", "")

    def extract_full_text(self, image_path: str) -> Optional[str]:
        """Alias for extract_text — returns full OCR text from an image."""
        return self.extract_text(image_path)

    def extract_text_with_positions(self, image_path: str) -> Optional[Dict]:
        """
        Extract all text from an image WITH bounding box positions.
        Returns the full text plus individual word detections with coordinates.

        Used for GREEN zone (schematic area) where we need to know WHERE
        each piece of text is located on the page.

        Args:
            image_path: Path to the image file

        Returns:
            Dict with 'full_text' and 'detections' list, or None on error
        """
        if not self.api_key:
            return None

        # Read and encode image
        with open(image_path, "rb") as f:
            image_b64 = base64.b64encode(f.read()).decode("utf-8")

        # Build request
        request_body = {
            "requests": [
                {
                    "image": {"content": image_b64},
                    "features": [
                        {"type": "DOCUMENT_TEXT_DETECTION", "maxResults": 1000}
                    ]
                }
            ]
        }

        # Call API
        url = f"{VISION_API_URL}?key={self.api_key}"
        response = requests.post(url, json=request_body)

        if response.status_code != 200:
            print(f"✗ Google Vision API error: {response.status_code}")
            return None

        result = response.json()
        resp0 = result.get("responses", [{}])[0]
        annotations = resp0.get("textAnnotations", [])
        full_annotation = resp0.get("fullTextAnnotation", {})

        if not annotations:
            return {
                "full_text": "",
                "detections": [],
                "detection_count": 0,
                "paragraphs": [],
                "paragraph_count": 0,
            }

        # First annotation is the full concatenated text
        full_text = annotations[0].get("description", "")

        # Remaining annotations are individual word detections
        detections = []
        for ann in annotations[1:]:
            vertices = ann.get("boundingPoly", {}).get("vertices", [])
            xs = [v.get("x", 0) for v in vertices]
            ys = [v.get("y", 0) for v in vertices]

            x = min(xs)
            y = min(ys)
            width = max(xs) - x
            height = max(ys) - y

            # Determine orientation from aspect ratio
            orientation = "vertical" if (height / width > 2.0 if width > 0 else False) else "horizontal"

            detections.append({
                "text": ann.get("description", ""),
                "x": x,
                "y": y,
                "width": width,
                "height": height,
                "orientation": orientation,
            })

        # Parse fullTextAnnotation hierarchy:
        #   pages[] -> blocks[] -> paragraphs[] -> words[] -> symbols[]
        # Each paragraph is a Google-grouped cluster of words.
        # We return:
        #   text_joined   : words concatenated with spaces
        #   text_nospace  : words concatenated without spaces
        #   words         : list of word texts (for debugging)
        #   bounding box  : tightest rectangle around the paragraph
        paragraphs = []
        for page in full_annotation.get("pages", []):
            for block in page.get("blocks", []):
                for para in block.get("paragraphs", []):
                    # Collect word texts
                    word_texts = []
                    for word in para.get("words", []):
                        word_text = "".join(
                            s.get("text", "") for s in word.get("symbols", [])
                        )
                        word_texts.append(word_text)

                    text_joined = " ".join(word_texts)
                    text_nospace = "".join(word_texts)

                    # Paragraph bounding box
                    verts = para.get("boundingBox", {}).get("vertices", [])
                    if verts:
                        xs = [v.get("x", 0) for v in verts]
                        ys = [v.get("y", 0) for v in verts]
                        px = min(xs)
                        py = min(ys)
                        pw = max(xs) - px
                        ph = max(ys) - py
                    else:
                        px = py = pw = ph = 0

                    # Orientation from aspect ratio of the paragraph box
                    orientation = (
                        "vertical" if (pw > 0 and ph / pw > 2.0) else "horizontal"
                    )

                    paragraphs.append({
                        "text_joined": text_joined,
                        "text_nospace": text_nospace,
                        "words": word_texts,
                        "word_count": len(word_texts),
                        "x": px,
                        "y": py,
                        "width": pw,
                        "height": ph,
                        "orientation": orientation,
                    })

        return {
            "full_text": full_text,
            "detections": detections,
            "detection_count": len(detections),
            "paragraphs": paragraphs,
            "paragraph_count": len(paragraphs),
        }

    # ------------------------------------------------------------------
    # Parts List — Column-Boundary Extraction
    # ------------------------------------------------------------------
    # Only reads text inside 5 defined column zones. Everything else
    # on the page is ignored — no wasted OCR processing.
    #
    # Column boundaries (pixel X-ranges at 200 DPI render):
    #   1. Quantity            X: 140 – 215
    #   2. Description         X: 215 – 700
    #   3. Manufacturer Data   X: 700 – 1360
    #   4. Schematic Location  X: 1360 – 1720
    #   5. Crane Location      X: 1720 – 1830
    #
    # Data rows live between Y: 360 – 1100 (skips header + footer)
    # ------------------------------------------------------------------

    # Default column boundaries for Noell crane parts lists at 200 DPI
    # Snapped to detected table grid lines for accuracy
    PARTS_COLUMNS = {
        "quantity":      (165, 230),
        "description":   (230, 705),
        "mfg_data":      (705, 1335),
        "symbol":        (1395, 1555),
        "sheet_ref":     (1555, 1730),
        "crane_loc":     (1730, 1825),
    }
    PARTS_ROW_Y_MIN = 360
    PARTS_ROW_Y_MAX = 1450
    PARTS_ROW_TOLERANCE = 40  # Y pixels to group into same row

    def detect_table_grid(self, image_path: str) -> Optional[Dict]:
        """
        Auto-detect vertical table grid lines from a parts list page image.
        Works on scanned paper copies where grid positions shift between pages.

        Strategy:
        1. Sample multiple horizontal slices through the data area
        2. Find dark vertical runs (table border lines)
        3. Cluster X-positions that appear consistently across slices
        4. Map the 9 expected grid lines to the 6 column boundaries

        Expected Noell parts list grid (left to right):
          Line 0: left edge of quantity
          Line 1: quantity | description border
          Line 2: description | mfg data border
          Line 3: mfg data | item number border (gap column)
          Line 4: item number | symbol border
          Line 5: symbol | sheet ref border
          Line 6: sheet ref | crane loc border
          Line 7: crane loc | general remarks border
          Line 8: right edge (optional)

        Args:
            image_path: Path to the rendered parts list page image

        Returns:
            Dict with column boundaries, or None if detection fails
        """
        img = Image.open(image_path)
        arr = np.array(img)
        height, width = arr.shape[:2]

        # Sample Y positions through the data area
        y_samples = list(range(400, min(1400, height - 50), 50))

        all_line_xs = []

        for y in y_samples:
            row = arr[y, :, :]
            # Dark pixels: all RGB channels < 80
            dark = np.all(row < 80, axis=1)

            # Find runs of dark pixels (vertical grid lines appear as dark columns)
            in_dark = False
            start = 0
            for x in range(width):
                if dark[x] and not in_dark:
                    start = x
                    in_dark = True
                elif not dark[x] and in_dark:
                    mid = (start + x) // 2
                    run_width = x - start
                    # Table grid lines are thin (1-5px), skip thick dark regions
                    if run_width <= 8:
                        all_line_xs.append(mid)
                    in_dark = False

        if not all_line_xs:
            return None

        # Cluster X positions: round to nearest 10px, count occurrences
        from collections import Counter
        rounded = [round(x / 10) * 10 for x in all_line_xs]
        counts = Counter(rounded)

        # Keep lines that appear in at least 40% of sampled rows
        min_count = len(y_samples) * 0.4
        consistent = sorted([x for x, c in counts.items() if c >= min_count])

        if len(consistent) < 6:
            # Not enough grid lines found, fall back to defaults
            return None

        # Map grid lines to columns
        # The Noell parts list has these approximate X-ratio positions:
        #   ~7%, ~10%, ~30%, ~57%, ~60%, ~67%, ~74%, ~78%, ~91%
        # We need to identify which lines correspond to which column borders

        # Strategy: find lines closest to expected proportional positions
        expected_ratios = [0.07, 0.10, 0.30, 0.57, 0.60, 0.67, 0.74, 0.78]
        expected_xs = [int(r * width) for r in expected_ratios]

        # Match each expected position to nearest detected line
        matched = []
        for ex in expected_xs:
            best = min(consistent, key=lambda x: abs(x - ex))
            # Only accept if within 50px of expected
            if abs(best - ex) < 50:
                matched.append(best)
            else:
                matched.append(ex)  # Fall back to expected

        # Build column boundaries from matched grid lines
        # matched[0] = left edge quantity
        # matched[1] = quantity | description
        # matched[2] = description | mfg data
        # matched[3] = mfg data end (item # column we skip)
        # matched[4] = symbol start
        # matched[5] = symbol | sheet ref
        # matched[6] = sheet ref | crane loc
        # matched[7] = crane loc end

        columns = {
            "quantity":      (matched[0], matched[1]),
            "description":   (matched[1], matched[2]),
            "mfg_data":      (matched[2], matched[3]),
            "symbol":        (matched[4], matched[5]),
            "sheet_ref":     (matched[5], matched[6]),
            "crane_loc":     (matched[6], matched[7]),
        }

        # Also detect horizontal grid boundaries (top/bottom of data area)
        # Sample a vertical slice through the middle
        x_mid = width // 2
        col_slice = arr[:, x_mid, :]
        dark_v = np.all(col_slice < 80, axis=1)

        h_lines = []
        in_dark = False
        for y in range(height):
            if dark_v[y] and not in_dark:
                start = y
                in_dark = True
            elif not dark_v[y] and in_dark:
                mid = (start + y) // 2
                run_h = y - start
                if run_h <= 8:
                    h_lines.append(mid)
                in_dark = False

        # Find the header line (around Y=350-400) and footer line (around Y=1400-1500)
        y_min = self.PARTS_ROW_Y_MIN
        y_max = self.PARTS_ROW_Y_MAX
        for hl in h_lines:
            if 300 < hl < 420:
                y_min = hl + 5  # Just below the header line
            if 1350 < hl < 1500:
                y_max = hl - 5  # Just above the footer line

        return {
            "columns": columns,
            "y_min": y_min,
            "y_max": y_max,
            "grid_lines_x": matched,
            "grid_lines_y": [y_min, y_max],
            "image_size": (width, height),
        }

    def extract_parts_list(self, image_path: str, columns: Dict = None) -> Optional[Dict]:
        """
        Extract parts list table using column-boundary approach.

        1. OCR the full page to get text + (x,y) positions
        2. Filter detections to only those inside the 5 column zones
        3. Group by Y-position into rows
        4. Build structured parts records

        Args:
            image_path: Path to the rendered parts list page image
            columns: Optional override for column X-boundaries

        Returns:
            Dict with 'parts' list and 'lookup' table, or None on error
        """
        raw = self.extract_text_with_positions(image_path)
        if raw is None:
            return None

        # Auto-detect grid lines if no columns provided
        if columns is None:
            grid = self.detect_table_grid(image_path)
            if grid:
                cols = grid["columns"]
                y_min = grid["y_min"]
                y_max = grid["y_max"]
            else:
                # Fall back to defaults
                cols = self.PARTS_COLUMNS
                y_min = self.PARTS_ROW_Y_MIN
                y_max = self.PARTS_ROW_Y_MAX
        else:
            cols = columns
            y_min = self.PARTS_ROW_Y_MIN
            y_max = self.PARTS_ROW_Y_MAX

        # Step 1: Assign each detection to a column (or discard it)
        column_detections = {col: [] for col in cols}

        for d in raw["detections"]:
            cx = d["x"] + d["width"] // 2  # center X of detection
            cy = d["y"] + d["height"] // 2  # center Y

            # Skip if outside data row Y-range
            if cy < y_min or cy > y_max:
                continue

            # Assign to column based on center X
            for col_name, (x_start, x_end) in cols.items():
                if x_start <= cx <= x_end:
                    column_detections[col_name].append(d)
                    break

        # Step 2: Find row Y-positions from the sheet_ref column
        # (most reliable — every valid row has a sheet reference)
        row_ys = []
        for d in sorted(column_detections["sheet_ref"], key=lambda x: x["y"]):
            cy = d["y"]
            # Check if this Y is close to an existing row
            merged = False
            for i, ry in enumerate(row_ys):
                if abs(cy - ry) <= self.PARTS_ROW_TOLERANCE:
                    merged = True
                    break
            if not merged:
                row_ys.append(cy)

        # Step 3: For each row Y, collect text from all columns
        parts = []
        seen = set()

        for row_y in row_ys:
            row_data = {}
            for col_name in cols:
                # Get all detections in this column near this row Y
                words = []
                for d in column_detections[col_name]:
                    if abs(d["y"] - row_y) <= self.PARTS_ROW_TOLERANCE:
                        words.append(d)
                # Sort left-to-right, join text
                words.sort(key=lambda w: w["x"])
                row_data[col_name] = " ".join(w["text"] for w in words)

            # Step 4: Parse the row fields from separate columns
            qty_text = row_data.get("quantity", "").strip()
            desc_text = row_data.get("description", "").strip()
            mfg_text = row_data.get("mfg_data", "").strip()
            sym_text = row_data.get("symbol", "").strip()
            ref_text = row_data.get("sheet_ref", "").strip()
            crane_text = row_data.get("crane_loc", "").strip()

            # Extract symbol (e.g., "-CB1", "☑CB1", "SCB1", "FB1" -> "-CB1")
            symbol = ""
            sym_match = re.search(r'[-☑S]?([A-Z]{1,5}\d{0,3})\b', sym_text)
            if sym_match:
                symbol = f"-{sym_match.group(1)}"

            # Extract sheet reference (e.g., "= 10 / 102.2" -> "=10/102.2")
            sheet_ref = ""
            sheet_match = re.search(r'=?\s*(\d{1,2})\s*/\s*(\d{2,3}\.\d)', ref_text)
            if sheet_match:
                sheet_ref = f"={sheet_match.group(1)}/{sheet_match.group(2)}"

            # Extract location (e.g., "+ HVC1" -> "+HVC1")
            location = ""
            loc_match = re.search(r'\+?\s*([A-Z]{2,5}\d?)\b', crane_text)
            if loc_match:
                location = f"+{loc_match.group(1)}"

            # Quantity
            qty_match = re.search(r'(\d+)', qty_text)
            quantity = qty_match.group(1) if qty_match else ""

            # Split mfg_data into part_number and manufacturer
            # Part numbers come first (alphanumeric with dashes)
            # Manufacturer names come after (text-only)
            part_number = ""
            manufacturer = ""
            if mfg_text:
                # Try to find known manufacturer names
                known_mfgs = [
                    'Industrial Power Sys', 'Powercon', 'Ferraz', 'Siemens',
                    'Magnetic Technologie', 'ABB', 'Schneider', 'Eaton',
                ]
                for mfg in known_mfgs:
                    if mfg.lower() in mfg_text.lower():
                        manufacturer = mfg
                        # Everything before the manufacturer name is the part number
                        idx = mfg_text.lower().index(mfg.lower())
                        part_number = mfg_text[:idx].strip().rstrip('.')
                        break
                if not manufacturer:
                    part_number = mfg_text

            # Skip rows with no symbol and no sheet reference
            if not symbol and not sheet_ref:
                continue

            # Deduplicate
            key = (symbol, sheet_ref)
            if key in seen:
                continue
            seen.add(key)

            parts.append({
                "quantity": quantity,
                "description": desc_text,
                "part_number": part_number,
                "manufacturer": manufacturer,
                "symbol": symbol,
                "sheet_reference": sheet_ref,
                "location": location,
            })

        # Build lookup: sheet_ref -> list of symbols
        lookup = {}
        for p in parts:
            ref = p["sheet_reference"]
            if ref and ref not in lookup:
                lookup[ref] = []
            if ref and p["symbol"] and p["symbol"] not in lookup[ref]:
                lookup[ref].append(p["symbol"])

        return {
            "parts": parts,
            "parts_count": len(parts),
            "lookup": lookup,
            "columns_used": {k: list(v) for k, v in cols.items()},
        }

    def get_parts_column_boundaries(self) -> Dict:
        """Return the current column boundaries for visualization"""
        return {
            "columns": self.PARTS_COLUMNS,
            "y_min": self.PARTS_ROW_Y_MIN,
            "y_max": self.PARTS_ROW_Y_MAX,
        }

    def catalog_title_block(self, image_path: str) -> Optional[Dict[str, str]]:
        """
        Extract structured catalog data from a title block image.
        Runs OCR then parses the text with regex for known fields.

        Args:
            image_path: Path to the cropped title block image

        Returns:
            Dict with: sheet_number, section, location, title, drawing_number
        """
        raw_text = self.extract_text(image_path)
        if raw_text is None:
            return None

        return self.parse_title_block(raw_text)

    def parse_title_block(self, text: str) -> Dict[str, str]:
        """
        Parse raw OCR text from a title block into structured fields.

        Known title block layout (from Noell crane schematics):
        - Section code: =XX format (e.g., =10, =61)
        - Location: +XX format (e.g., +E3, +E4)
        - Sheet number: "sheet XXX" or standalone 3-digit number near bottom-right
        - Drawing number: long number like 7869050700-10
        - Title: descriptive text like "HV-supply", "Crane drives"

        Args:
            text: Raw OCR text from title block

        Returns:
            Dict with parsed fields (empty string if not found)
        """
        result = {
            "sheet_number": "",
            "section": "",
            "location": "",
            "title": "",
            "drawing_number": "",
        }

        # --- Section code: =XX (e.g., =10, =61) ---
        section_match = re.search(r'=(\d{1,2})\b', text)
        if section_match:
            result["section"] = f"={section_match.group(1)}"

        # --- Location: +XX (e.g., +E3, +E4, +OPC) ---
        location_match = re.search(r'\+([A-Z]\w{1,4})\b', text)
        if location_match:
            result["location"] = f"+{location_match.group(1)}"

        # --- Sheet number: "sheet XXX" or "sh." pattern ---
        # Try "sheet 101" or "sheet: 101" first
        sheet_match = re.search(r'sheet\s*:?\s*(\d{2,3})', text, re.IGNORECASE)
        if sheet_match:
            result["sheet_number"] = sheet_match.group(1)
        else:
            # Try standalone "sh." pattern
            sh_match = re.search(r'sh\.?\s*(\d{2,3})', text, re.IGNORECASE)
            if sh_match:
                result["sheet_number"] = sh_match.group(1)
            else:
                # Look for 3-digit number that could be a sheet number (100-999)
                # Usually appears near "of" or at end of title block
                three_digit = re.findall(r'\b(\d{3})\b', text)
                # Filter to likely sheet numbers (100-999, not part of longer numbers)
                for num in three_digit:
                    n = int(num)
                    if 100 <= n <= 999:
                        result["sheet_number"] = num
                        break

        # --- Drawing number: long format like 7869050700-10 ---
        drawing_match = re.search(r'(\d{7,10}[-/]\d{1,3})', text)
        if drawing_match:
            result["drawing_number"] = drawing_match.group(1)

        # --- Title: common schematic titles ---
        # Look for known patterns in crane schematics
        title_patterns = [
            r'(HV[- ]supply)',
            r'(LV[- ]supply)',
            r'(Crane\s+drives?)',
            r'(PLC\s+\w+)',
            r'(Motor\s+\w+)',
            r'(Lighting)',
            r'(Hoist\s+\w+)',
            r'(Trolley\s+\w+)',
            r'(Gantry\s+\w+)',
            r'(Boom\s+\w+)',
            r'(circuit\s+diagram)',
        ]
        for pattern in title_patterns:
            title_match = re.search(pattern, text, re.IGNORECASE)
            if title_match:
                result["title"] = title_match.group(1)
                break

        # If no known title matched, try to find it from the title field area
        # Title is usually a short descriptive phrase
        if not result["title"]:
            # Look for capitalized phrases that might be titles
            lines = text.split('\n')
            for line in lines:
                line = line.strip()
                # Title is usually short, descriptive, and not a number
                if (5 < len(line) < 40
                    and not line.startswith(('=', '+', '/'))
                    and not re.match(r'^[\d./-]+$', line)
                    and not any(skip in line.lower() for skip in
                               ['date', 'revision', 'design', 'check', 'norm',
                                'maersk', 'noell', 'sources', 'drawing'])):
                    result["title"] = line
                    break

        return result
