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
from typing import Dict, List, Optional

import requests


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
        annotations = result.get("responses", [{}])[0].get("textAnnotations", [])

        if not annotations:
            return {"full_text": "", "detections": [], "detection_count": 0}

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

        return {
            "full_text": full_text,
            "detections": detections,
            "detection_count": len(detections),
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
