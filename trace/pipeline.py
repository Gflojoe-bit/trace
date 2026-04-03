"""
Pipeline — Orchestrates PDF rendering and extraction for both zones.
RED zone (L-shape): Section/location + sheet number via Google Vision OCR.
GREEN zone: Schematic area raw text extraction via Google Vision OCR.

Uses boundary_dimensions.json for exact crop coordinates.
"""

import json
import re
from pathlib import Path

from trace.pdf_renderer import PDFRenderer
from trace.google_ocr import GoogleOCR
from trace.extraction_schema import validate_catalog, validate_schematic_text
from trace import registry


def _parse_red_zone(text_a: str, text_b: str) -> dict:
    """
    Parse text from RED zone L-shape boxes into catalog fields.

    Args:
        text_a: OCR text from box_a (section + location, e.g. "=10 +E3")
        text_b: OCR text from box_b (sheet number, e.g. "sheet 101 103 sh.")

    Returns:
        Dict with section, location, sheet_number, total_sheets
    """
    result = {}

    # Box A: section (=XX) and location (+XXX)
    section_match = re.search(r'=\s*(\d+)', text_a or "")
    if section_match:
        result["section"] = f"={section_match.group(1)}"

    location_match = re.search(r'\+\s*([A-Z0-9]+)', text_a or "")
    if location_match:
        result["location"] = f"+{location_match.group(1)}"

    # Box B: sheet number and total sheets
    sheet_match = re.search(r'sheet\s*(\d+)', text_b or "", re.IGNORECASE)
    if sheet_match:
        result["sheet_number"] = sheet_match.group(1)

    total_match = re.search(r'(\d+)\s*sh', text_b or "", re.IGNORECASE)
    if total_match:
        result["total_sheets"] = total_match.group(1)

    return result if result else None


def catalog_pdf(pdf_path: str, dpi: int = 200,
                output_dir: str = "extraction_results",
                registry_path: str = "schematic_registry.json") -> dict:
    """
    Catalog a PDF by extracting title block data from each page.
    Uses Google Vision OCR on the RED zone (title block crop).

    Args:
        pdf_path: Path to the PDF file
        dpi: Render resolution
        output_dir: Directory for individual JSON outputs
        registry_path: Path to the registry JSON file

    Returns:
        Summary dict with results
    """
    pdf_path = str(Path(pdf_path).resolve())
    pdf_name = Path(pdf_path).name

    # Initialize components
    renderer = PDFRenderer()
    ocr = GoogleOCR()

    if not ocr.is_available():
        return {"error": "Google Vision API not available. Set GOOGLE_VISION_API_KEY."}

    # Create output directory
    Path(output_dir).mkdir(exist_ok=True)

    # Load registry
    reg = registry.load(registry_path)

    # Get page count
    total_pages = renderer.get_page_count(pdf_path)
    print(f"\nCataloging: {pdf_name} ({total_pages} pages)")
    print(f"Using: Google Vision OCR (title block only)")
    print(f"{'='*50}")

    results = []
    success_count = 0

    for page_num in range(1, total_pages + 1):
        # Render RED zone crops (L-shape: box_a + box_b)
        cached = renderer.is_cached(pdf_path, page_num, "red_a")
        title_imgs = renderer.render_title_block(pdf_path, page_num, dpi)
        cache_status = "cached" if cached else "rendered"

        print(f"  Page {page_num}/{total_pages}: {cache_status}", end=" | ")

        # Extract catalog data via Google Vision OCR on both boxes
        print("OCR...", end=" ")
        raw_a = ocr.extract_full_text(title_imgs["box_a"])
        raw_b = ocr.extract_full_text(title_imgs["box_b"])

        # Parse the L-shape fields
        raw_data = _parse_red_zone(raw_a, raw_b)

        if raw_data:
            # Validate and enrich
            catalog_data = validate_catalog(raw_data, source_pdf=pdf_name, page_number=page_num)

            # Store in registry
            registry.store_catalog(reg, pdf_name, page_num, catalog_data,
                                   pdf_path=pdf_path, total_pages=total_pages)

            # Write individual JSON
            out_file = Path(output_dir) / f"{Path(pdf_path).stem}_page_{page_num}_catalog.json"
            with open(out_file, "w") as f:
                json.dump(catalog_data, f, indent=2)

            sheet = catalog_data.get("sheet_number", "?")
            section = catalog_data.get("section", "?")
            title = catalog_data.get("title", "")
            print(f"done → sheet {sheet}, section {section}, \"{title}\"")

            results.append(catalog_data)
            success_count += 1
        else:
            print("FAILED")
            results.append(None)

    # Save registry
    registry.save(reg, registry_path)

    print(f"\n{'='*50}")
    print(f"Cataloged {success_count}/{total_pages} pages")
    print(f"Registry: {registry_path}")
    print(f"Details:  {output_dir}/")

    return {
        "pdf": pdf_name,
        "total_pages": total_pages,
        "pages_cataloged": success_count,
        "output_dir": output_dir,
        "registry_path": registry_path,
        "results": results,
    }


def extract_schematic_text(pdf_path: str, dpi: int = 200,
                           output_dir: str = "extraction_results",
                           registry_path: str = "schematic_registry.json") -> dict:
    """
    Extract ALL text from the schematic area (GREEN zone) of each page.
    Uses Google Vision OCR — returns raw text with positions. No parsing.

    Args:
        pdf_path: Path to the PDF file
        dpi: Render resolution
        output_dir: Directory for individual JSON outputs
        registry_path: Path to the registry JSON file

    Returns:
        Summary dict with results
    """
    pdf_path = str(Path(pdf_path).resolve())
    pdf_name = Path(pdf_path).name

    # Initialize components
    renderer = PDFRenderer()
    ocr = GoogleOCR()

    if not ocr.is_available():
        return {"error": "Google Vision API not available. Set GOOGLE_VISION_API_KEY."}

    # Create output directory
    Path(output_dir).mkdir(exist_ok=True)

    # Load registry
    reg = registry.load(registry_path)

    # Get page count
    total_pages = renderer.get_page_count(pdf_path)
    print(f"\nExtracting schematic text: {pdf_name} ({total_pages} pages)")
    print(f"Using: Google Vision OCR (schematic area)")
    print(f"{'='*50}")

    results = []
    success_count = 0
    total_detections = 0

    for page_num in range(1, total_pages + 1):
        # Render schematic area crop
        cached = renderer.is_cached(pdf_path, page_num, "schematic")
        schematic_img = renderer.render_schematic_area(pdf_path, page_num, dpi)
        cache_status = "cached" if cached else "rendered"

        print(f"  Page {page_num}/{total_pages}: {cache_status}", end=" | ")

        # Extract text with positions via Google Vision OCR
        print("OCR...", end=" ")
        raw_data = ocr.extract_text_with_positions(schematic_img)

        if raw_data is not None:
            # Validate and enrich
            schematic_data = validate_schematic_text(raw_data, source_pdf=pdf_name, page_number=page_num)

            # Store in registry
            registry.store_schematic_text(reg, pdf_name, page_num, schematic_data,
                                          pdf_path=pdf_path, total_pages=total_pages)

            # Write individual JSON
            out_file = Path(output_dir) / f"{Path(pdf_path).stem}_page_{page_num}_schematic.json"
            with open(out_file, "w") as f:
                json.dump(schematic_data, f, indent=2)

            count = schematic_data.get("detection_count", 0)
            total_detections += count
            print(f"done → {count} text detections")

            results.append(schematic_data)
            success_count += 1
        else:
            print("FAILED")
            results.append(None)

    # Save registry
    registry.save(reg, registry_path)

    print(f"\n{'='*50}")
    print(f"Extracted {success_count}/{total_pages} pages ({total_detections} total detections)")
    print(f"Registry: {registry_path}")
    print(f"Details:  {output_dir}/")

    return {
        "pdf": pdf_name,
        "total_pages": total_pages,
        "pages_extracted": success_count,
        "total_detections": total_detections,
        "output_dir": output_dir,
        "registry_path": registry_path,
        "results": results,
    }
