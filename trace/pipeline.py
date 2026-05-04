"""
Pipeline — Orchestrates PDF rendering and extraction for both zones.
RED zone (L-shape): Section/location + sheet number via Google Vision OCR.
GREEN zone: Schematic area raw text extraction via Google Vision OCR.

Uses boundary_dimensions.json for exact crop coordinates.
"""

import csv
import json
import re
import shutil
from pathlib import Path
from typing import Optional

from trace.pdf_renderer import PDFRenderer
from trace.google_ocr import GoogleOCR
from trace.extraction_schema import validate_catalog, validate_schematic_text
from trace import registry
from trace.paragraph_filter import apply_filter, load_glossary
from trace.annotator import annotate


def _esc_for_csv(value):
    """Prefix '*' to any string starting with '=' so Excel/Numbers
    doesn't interpret it as a formula on CSV import."""
    if isinstance(value, str) and value.startswith("="):
        return "*" + value
    return value


def _write_filtered_csv(csv_path: Path, section: str, sheet: str,
                        page_num: int, filtered: list) -> None:
    """Write filtered paragraphs to CSV.

    Columns:
      - text_nospace      Excel-safe (starts with '*' if '='-prefixed)
      - text_joined       Excel-safe, with spaces between words
      - text_normalized   Raw clean form (no spaces, no Excel escape).
                          This is what search-db and other programmatic
                          consumers should read.
      - text_kind         Classification: wire_tag | xref |
                          component_id | note | other
      - fuzz_corrected    Rule C correction log, e.g. 'VZ->V2;GOW->GDW'
    """
    with open(csv_path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow([
            "section", "sheet", "page", "origin_idx", "sub_idx", "rule",
            "text_nospace", "text_joined", "text_normalized", "text_kind",
            "word_count", "orientation",
            "x", "y", "width", "height", "center_x", "center_y", "tight",
            "fuzz_corrected",
        ])
        for p in filtered:
            fuzz = p.get("fuzz_corrections") or []
            fuzz_str = ";".join(f"{c['original']}->{c['corrected']}"
                                for c in fuzz)
            # text_normalized: raw clean, no Excel escape.
            # Matches text_nospace but without the '*' prefix.
            text_normalized = p.get("text_normalized",
                                    p.get("text_nospace", ""))
            w.writerow([
                _esc_for_csv(section), sheet, page_num,
                p.get("origin_idx", ""), p.get("sub_idx", 0),
                p.get("rule", ""),
                _esc_for_csv(p.get("text_nospace", "")),
                _esc_for_csv(p.get("text_joined", "")),
                text_normalized,              # no escape — programmatic readers
                p.get("text_kind", "other"),
                p.get("word_count", len(p.get("words", []))),
                p.get("orientation", ""),
                p["x"], p["y"], p["width"], p["height"],
                p["x"] + p["width"] // 2, p["y"] + p["height"] // 2,
                p.get("tight", False),
                fuzz_str,
            ])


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


def catalog_pdf(pdf_path: str, dpi: int = 500,
                output_dir: str = "extraction_results",
                registry_path: str = "schematic_registry.json",
                page: Optional[int] = None) -> dict:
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
    if page is not None:
        if not 1 <= page <= total_pages:
            raise ValueError(f"--page {page} out of range 1..{total_pages}")
        pages_to_process = [page]
        print(f"\nCataloging: {pdf_name} (page {page} of {total_pages})")
    else:
        pages_to_process = list(range(1, total_pages + 1))
        print(f"\nCataloging: {pdf_name} ({total_pages} pages)")
    print(f"Using: Google Vision OCR (title block only)")
    print(f"{'='*50}")

    results = []
    success_count = 0

    for page_num in pages_to_process:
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


def extract_schematic_text(pdf_path: str, dpi: int = 500,
                           output_dir: str = "extraction_results",
                           registry_path: str = "schematic_registry.json",
                           apply_paragraph_filter: bool = False,
                           annotate_output: bool = False,
                           knowledge_path: Optional[str] = None,
                           section_code: str = "=10",
                           page: Optional[int] = None) -> dict:
    """
    Extract ALL text from the schematic area (GREEN zone) of each page.
    Uses Google Vision OCR — returns raw text with positions. No parsing.

    Args:
        pdf_path: Path to the PDF file
        dpi: Render resolution
        output_dir: Directory for individual JSON outputs
        registry_path: Path to the registry JSON file
        apply_paragraph_filter: If True, run paragraph_filter.apply_filter
            on Google's paragraph groupings to split doubled cross-refs,
            cross-ref tails, decimal overflows, and digit-only glues.
            Writes a CSV of filtered paragraphs alongside the JSON.
        annotate_output: If True, draw every filtered paragraph bbox onto
            the rendered schematic PNG and save to output_dir.
        knowledge_path: Path to trace_knowledge.json for the glossary
            (sections + locations). Required when apply_paragraph_filter
            is True; falls back to './trace_knowledge.json' if None.
        section_code: Section tag (e.g. '=10') embedded in the CSV.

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

    # Load glossary if the filter is enabled
    sections = set()
    locations = set()
    if apply_paragraph_filter:
        kp = knowledge_path or "trace_knowledge.json"
        sections, locations = load_glossary(kp)
        print(f"Paragraph filter enabled — loaded {len(sections)} sections, "
              f"{len(locations)} locations")

    # Load registry
    reg = registry.load(registry_path)

    # Get page count
    total_pages = renderer.get_page_count(pdf_path)
    if page is not None:
        if not 1 <= page <= total_pages:
            raise ValueError(f"--page {page} out of range 1..{total_pages}")
        pages_to_process = [page]
        print(f"\nExtracting schematic text: {pdf_name} (page {page} of {total_pages})")
    else:
        pages_to_process = list(range(1, total_pages + 1))
        print(f"\nExtracting schematic text: {pdf_name} ({total_pages} pages)")
    print(f"Using: Google Vision OCR (schematic area)")
    print(f"{'='*50}")

    pdf_stem = Path(pdf_path).stem
    results = []
    success_count = 0
    total_detections = 0
    total_filtered = 0

    for page_num in pages_to_process:
        # Render schematic area crop
        cached = renderer.is_cached(pdf_path, page_num, "schematic")
        schematic_img = renderer.render_schematic_area(pdf_path, page_num, dpi)
        cache_status = "cached" if cached else "rendered"

        print(f"  Page {page_num}/{total_pages}: {cache_status}", end=" | ")

        # Extract text with positions via Google Vision OCR
        print("OCR...", end=" ")
        raw_data = ocr.extract_text_with_positions(schematic_img)

        if raw_data is None:
            print("FAILED")
            results.append(None)
            continue

        # Validate and enrich
        schematic_data = validate_schematic_text(
            raw_data, source_pdf=pdf_name, page_number=page_num
        )

        # Apply paragraph filter if requested
        filtered = None
        if apply_paragraph_filter:
            paragraphs = schematic_data.get("paragraphs", [])
            detections = schematic_data.get("detections", [])
            filtered = apply_filter(paragraphs, detections, sections,
                                    locations=locations)
            schematic_data["filtered_paragraphs"] = filtered
            schematic_data["filtered_count"] = len(filtered)

        # Store in registry
        registry.store_schematic_text(
            reg, pdf_name, page_num, schematic_data,
            pdf_path=pdf_path, total_pages=total_pages,
        )

        # Write individual JSON
        out_file = Path(output_dir) / f"{pdf_stem}_page_{page_num}_schematic.json"
        with open(out_file, "w") as f:
            json.dump(schematic_data, f, indent=2)

        count = schematic_data.get("detection_count", 0)
        total_detections += count

        if filtered is not None:
            # Sheet number comes from the title-block OCR recorded by
            # catalog_pdf — sheets inside a PDF are not guaranteed to
            # be in page order, so we must not infer from page_num.
            catalog = registry.get_catalog(reg, pdf_name, page_num)
            sheet = (catalog or {}).get("sheet_number")
            if not sheet:
                raise RuntimeError(
                    f"No sheet_number recorded for {pdf_name} page {page_num}. "
                    f"Run catalog first: "
                    f"python pipeline.py {pdf_path} --dpi {dpi}"
                )
            csv_file = (Path(output_dir)
                        / f"{pdf_stem}_sheet_{sheet}_paragraphs.csv")
            _write_filtered_csv(csv_file, section_code, sheet, page_num, filtered)
            total_filtered += len(filtered)

            # Save the clean cropped schematic PNG alongside the CSV so
            # downstream wire tracers can work on the same coordinate
            # system that the filtered paragraphs were computed from.
            # `schematic_img` is the path to the cached cropped PNG that
            # Google Vision OCR'd — copying it avoids any re-encoding.
            clean_file = Path(output_dir) / f"{pdf_stem}_sheet_{sheet}.png"
            shutil.copy2(schematic_img, clean_file)

            # Annotate if requested
            if annotate_output:
                ann_file = (Path(output_dir)
                            / f"{pdf_stem}_sheet_{sheet}_annotated.png")
                annotate(schematic_img, filtered, str(ann_file))
                print(f"done → {count} words, "
                      f"{len(filtered)} filtered paragraphs, "
                      f"clean PNG + annotated")
            else:
                print(f"done → {count} words, "
                      f"{len(filtered)} filtered paragraphs, clean PNG")
        else:
            print(f"done → {count} text detections")

        results.append(schematic_data)
        success_count += 1

    # Save registry
    registry.save(reg, registry_path)

    print(f"\n{'='*50}")
    print(f"Extracted {success_count}/{total_pages} pages "
          f"({total_detections} total detections)")
    if apply_paragraph_filter:
        print(f"Filtered paragraphs total: {total_filtered}")
    print(f"Registry: {registry_path}")
    print(f"Details:  {output_dir}/")

    return {
        "pdf": pdf_name,
        "total_pages": total_pages,
        "pages_extracted": success_count,
        "total_detections": total_detections,
        "total_filtered": total_filtered if apply_paragraph_filter else None,
        "output_dir": output_dir,
        "registry_path": registry_path,
        "results": results,
    }
