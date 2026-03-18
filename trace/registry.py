"""
Registry — JSON-based storage for cataloged schematic data
"""

import json
from pathlib import Path
from typing import Optional


DEFAULT_REGISTRY_PATH = "schematic_registry.json"


def load(path: str = DEFAULT_REGISTRY_PATH) -> dict:
    """Load the registry from disk, or create an empty one"""
    registry_path = Path(path)
    if registry_path.exists():
        with open(registry_path, "r") as f:
            return json.load(f)
    return {"pdfs": {}}


def save(registry: dict, path: str = DEFAULT_REGISTRY_PATH):
    """Save the registry to disk"""
    with open(path, "w") as f:
        json.dump(registry, f, indent=2)


def store_catalog(registry: dict, pdf_name: str, page_num: int, data: dict,
                  pdf_path: str = "", total_pages: int = 0):
    """
    Store a catalog entry (title block data) for a page.

    Args:
        registry: The registry dict
        pdf_name: PDF filename (e.g., "10.pdf")
        page_num: Page number (1-indexed)
        data: CatalogEntry dict
        pdf_path: Full path to the PDF
        total_pages: Total number of pages in the PDF
    """
    pdfs = registry.setdefault("pdfs", {})

    if pdf_name not in pdfs:
        pdfs[pdf_name] = {
            "path": pdf_path,
            "total_pages": total_pages,
            "pages": {}
        }

    page_key = str(page_num)
    if page_key not in pdfs[pdf_name]["pages"]:
        pdfs[pdf_name]["pages"][page_key] = {}

    pdfs[pdf_name]["pages"][page_key]["catalog"] = data
    if total_pages:
        pdfs[pdf_name]["total_pages"] = total_pages


def get_catalog(registry: dict, pdf_name: str, page_num: int) -> Optional[dict]:
    """Retrieve catalog data for a specific page"""
    try:
        page_data = registry["pdfs"][pdf_name]["pages"][str(page_num)]
        # Handle both old flat format and new nested format
        return page_data.get("catalog", page_data)
    except KeyError:
        return None


def store_schematic_text(registry: dict, pdf_name: str, page_num: int, data: dict,
                         pdf_path: str = "", total_pages: int = 0):
    """
    Store schematic text extraction (GREEN zone) for a page.

    Args:
        registry: The registry dict
        pdf_name: PDF filename
        page_num: Page number (1-indexed)
        data: SchematicTextExtraction dict
        pdf_path: Full path to the PDF
        total_pages: Total pages in PDF
    """
    pdfs = registry.setdefault("pdfs", {})

    if pdf_name not in pdfs:
        pdfs[pdf_name] = {
            "path": pdf_path,
            "total_pages": total_pages,
            "pages": {}
        }

    page_key = str(page_num)
    if page_key not in pdfs[pdf_name]["pages"]:
        pdfs[pdf_name]["pages"][page_key] = {}

    # If existing data is flat (old catalog format), wrap it
    existing = pdfs[pdf_name]["pages"][page_key]
    if "catalog" not in existing and "schematic_text" not in existing and existing:
        # Migrate old flat catalog data into nested format
        pdfs[pdf_name]["pages"][page_key] = {"catalog": existing}

    pdfs[pdf_name]["pages"][page_key]["schematic_text"] = data
    if total_pages:
        pdfs[pdf_name]["total_pages"] = total_pages


def get_schematic_text(registry: dict, pdf_name: str, page_num: int) -> Optional[dict]:
    """Retrieve schematic text data for a specific page"""
    try:
        return registry["pdfs"][pdf_name]["pages"][str(page_num)]["schematic_text"]
    except KeyError:
        return None


def list_pdfs(registry: dict) -> list:
    """List all PDFs in the registry with their catalog status"""
    return [
        {
            "name": name,
            "total_pages": info.get("total_pages", 0),
            "cataloged_pages": len(info.get("pages", {})),
        }
        for name, info in registry.get("pdfs", {}).items()
    ]


def list_sheets(registry: dict) -> list:
    """List all cataloged sheets across all PDFs"""
    sheets = []
    for pdf_name, pdf_info in registry.get("pdfs", {}).items():
        for page_num, page_data in pdf_info.get("pages", {}).items():
            sheets.append({
                "pdf": pdf_name,
                "page": int(page_num),
                "sheet_number": page_data.get("sheet_number", ""),
                "section": page_data.get("section", ""),
                "location": page_data.get("location", ""),
                "title": page_data.get("title", ""),
            })
    return sheets
