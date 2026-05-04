"""
PDF Renderer — Converts PDF pages to images using PyMuPDF (fitz)
Supports zone cropping using boundary_dimensions.json for:
  - GREEN zone: schematic data area
  - RED zone (L-shape): section/location + sheet number
"""

import json
import os
from pathlib import Path
from typing import Dict, Optional, Tuple

import fitz  # PyMuPDF
from PIL import Image


CACHE_DIR = ".trace_cache"
BOUNDARY_FILE = "boundary_dimensions.json"


def load_boundaries(boundary_path: str = BOUNDARY_FILE) -> Optional[Dict]:
    """Load boundary dimensions from JSON file"""
    path = Path(boundary_path)
    if not path.exists():
        return None
    with open(path) as f:
        return json.load(f)


class PDFRenderer:
    """Renders PDF schematic pages to images with caching and zone cropping"""

    def __init__(self, cache_dir: str = CACHE_DIR, boundary_path: str = BOUNDARY_FILE):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(exist_ok=True)
        self.boundaries = load_boundaries(boundary_path)

    def _assert_dpi_matches(self, dpi: int) -> None:
        authored = self.boundaries.get("render_dpi") if self.boundaries else None
        if authored and dpi != authored:
            raise RuntimeError(
                f"DPI mismatch: boundary_dimensions.json was authored at "
                f"{authored} DPI, but renderer was called at {dpi} DPI. "
                f"Re-run with --dpi {authored} or update boundary_dimensions.json."
            )

    def _cache_path(self, pdf_path: str, page_num: int, suffix: str = "",
                    dpi: int = None) -> Path:
        """Compute cache file path for a rendered page.

        `dpi` is included in the filename when provided so that renders
        at different resolutions don't collide in the cache. Callers
        that don't know the DPI (e.g. is_cached() checks that pre-date
        the render) can omit it — the cache lookup will then match
        against the naive filename.
        """
        stem = Path(pdf_path).stem
        tag = f"_{suffix}" if suffix else ""
        dpi_tag = f"_{dpi}dpi" if dpi else ""
        return self.cache_dir / f"{stem}_page_{page_num}{dpi_tag}{tag}.png"

    def get_page_count(self, pdf_path: str) -> int:
        """Get the number of pages in a PDF"""
        doc = fitz.open(str(pdf_path))
        count = len(doc)
        doc.close()
        return count

    def render_page(self, pdf_path: str, page_num: int, dpi: int = 500) -> str:
        """
        Render a full PDF page to PNG.

        Args:
            pdf_path: Path to the PDF file
            page_num: Page number (1-indexed)
            dpi: Resolution for rendering

        Returns:
            Path to the rendered PNG file
        """
        cache_path = self._cache_path(pdf_path, page_num, dpi=dpi)
        if cache_path.exists():
            return str(cache_path)

        doc = fitz.open(str(pdf_path))
        if page_num < 1 or page_num > len(doc):
            doc.close()
            raise ValueError(f"Page {page_num} out of range (1-{len(doc)})")

        page = doc[page_num - 1]
        zoom = dpi / 72.0
        mat = fitz.Matrix(zoom, zoom)
        pix = page.get_pixmap(matrix=mat)

        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        img.save(str(cache_path), "PNG")

        doc.close()
        return str(cache_path)

    def render_title_block(self, pdf_path: str, page_num: int, dpi: int = 500) -> dict:
        """
        Render the RED zone (L-shape) as two crops:
          box_a: section and location (=10, +E3)
          box_b: sheet number and total sheets

        Uses boundary_dimensions.json for exact pixel coordinates.

        Returns:
            Dict with 'box_a' and 'box_b' image paths
        """
        cache_a = self._cache_path(pdf_path, page_num, "red_a", dpi=dpi)
        cache_b = self._cache_path(pdf_path, page_num, "red_b", dpi=dpi)

        if cache_a.exists() and cache_b.exists():
            return {"box_a": str(cache_a), "box_b": str(cache_b)}

        if not self.boundaries:
            raise RuntimeError("boundary_dimensions.json not found")

        self._assert_dpi_matches(dpi)

        full_path = self.render_page(pdf_path, page_num, dpi)
        img = Image.open(full_path)

        tb = self.boundaries["title_block_boundary"]

        # Box A: section + location (wider top of L)
        a = tb["box_a"]
        crop_a = img.crop((a["x"], a["y"], a["x_end"], a["y_end"]))
        crop_a.save(str(cache_a), "PNG")

        # Box B: sheet number (narrower bottom of L)
        b = tb["box_b"]
        crop_b = img.crop((b["x"], b["y"], b["x_end"], b["y_end"]))
        crop_b.save(str(cache_b), "PNG")

        return {"box_a": str(cache_a), "box_b": str(cache_b)}

    def render_schematic_area(self, pdf_path: str, page_num: int, dpi: int = 500) -> str:
        """
        Render the GREEN zone — schematic data area.
        Uses boundary_dimensions.json for exact pixel coordinates.

        Returns:
            Path to the cropped schematic area PNG
        """
        cache_path = self._cache_path(pdf_path, page_num, "schematic", dpi=dpi)
        if cache_path.exists():
            return str(cache_path)

        if not self.boundaries:
            raise RuntimeError("boundary_dimensions.json not found")

        self._assert_dpi_matches(dpi)

        full_path = self.render_page(pdf_path, page_num, dpi)
        img = Image.open(full_path)

        sb = self.boundaries["schematic_boundary"]
        cropped = img.crop((sb["x"], sb["y"], sb["x_end"], sb["y_end"]))
        cropped.save(str(cache_path), "PNG")

        return str(cache_path)

    def is_cached(self, pdf_path: str, page_num: int, suffix: str = "") -> bool:
        """Check if a page render is cached"""
        return self._cache_path(pdf_path, page_num, suffix).exists()

    def clear_cache(self, pdf_path: str = None):
        """Clear cached images, optionally for a specific PDF only"""
        if pdf_path:
            stem = Path(pdf_path).stem
            for f in self.cache_dir.glob(f"{stem}_*.png"):
                f.unlink()
        else:
            for f in self.cache_dir.glob("*.png"):
                f.unlink()

    def get_cache_size(self) -> int:
        """Get total size of cached images in bytes"""
        return sum(f.stat().st_size for f in self.cache_dir.glob("*.png"))
