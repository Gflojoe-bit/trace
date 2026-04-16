"""
Extraction Schema — Defines data shapes for catalog and page extractions
"""

from typing import TypedDict, List
from datetime import datetime


class CatalogEntry(TypedDict):
    """Title block metadata extracted from RED zone"""
    sheet_number: str
    section: str
    location: str
    title: str
    drawing_number: str
    page_number: int
    source_pdf: str
    indexed_with: str
    indexed_at: str


class TextDetection(TypedDict):
    """A single text detection with position"""
    text: str
    x: int
    y: int
    width: int
    height: int
    orientation: str


class SchematicTextExtraction(TypedDict):
    """Raw text extraction from GREEN zone (schematic area)"""
    full_text: str
    detections: List[TextDetection]
    detection_count: int
    page_number: int
    source_pdf: str
    indexed_with: str
    indexed_at: str


# Default values for catalog fields
CATALOG_DEFAULTS = {
    "sheet_number": "",
    "section": "",
    "location": "",
    "title": "",
    "drawing_number": "",
    "page_number": 0,
    "source_pdf": "",
    "indexed_with": "claude-vision-catalog",
    "indexed_at": "",
}


def validate_catalog(data: dict, source_pdf: str = "", page_number: int = 0) -> CatalogEntry:
    """
    Validate and fill missing fields in catalog data.

    Args:
        data: Raw extraction dict from Vision API
        source_pdf: Name of the source PDF file
        page_number: Page number in the PDF (1-indexed)

    Returns:
        Complete CatalogEntry with all fields populated
    """
    result = {}

    for key, default in CATALOG_DEFAULTS.items():
        value = data.get(key, default)

        # Ensure string fields are strings
        if isinstance(default, str) and not isinstance(value, str):
            value = str(value) if value else ""

        result[key] = value

    # Override metadata
    if source_pdf:
        result["source_pdf"] = source_pdf
    if page_number:
        result["page_number"] = page_number
    if not result["indexed_at"]:
        result["indexed_at"] = datetime.now().isoformat()

    return result


def validate_schematic_text(data: dict, source_pdf: str = "", page_number: int = 0) -> SchematicTextExtraction:
    """
    Validate and enrich raw schematic text extraction data.

    Args:
        data: Raw dict from GoogleOCR.extract_text_with_positions()
        source_pdf: Name of the source PDF file
        page_number: Page number in the PDF (1-indexed)

    Returns:
        Complete SchematicTextExtraction with metadata
    """
    return {
        "full_text": data.get("full_text", ""),
        "detections": data.get("detections", []),
        "detection_count": data.get("detection_count", 0),
        "paragraphs": data.get("paragraphs", []),
        "paragraph_count": data.get("paragraph_count", 0),
        "page_number": page_number,
        "source_pdf": source_pdf,
        "indexed_with": "google-vision-ocr",
        "indexed_at": datetime.now().isoformat(),
    }
