"""
PDF Renderer — Converts PDF pages to images using PyMuPDF (fitz)
Supports zone cropping for title block (RED zone) extraction.
"""

import os
from pathlib import Path
from typing import List

import fitz  # PyMuPDF
from PIL import Image


CACHE_DIR = ".trace_cache"

# Title block crop ratios (from actual schematics — 842x595pt pages)
# Bottom 15% of height, right 60% of width
TITLE_BLOCK_TOP_RATIO = 0.85      # start at 85% down the page
TITLE_BLOCK_LEFT_RATIO = 0.40     # start at 40% from left


class PDFRenderer:
    """Renders PDF schematic pages to images with caching and zone cropping"""

    def __init__(self, cache_dir: str = CACHE_DIR):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(exist_ok=True)

    def _cache_path(self, pdf_path: str, page_num: int, suffix: str = "") -> Path:
        """Compute cache file path for a rendered page"""
        stem = Path(pdf_path).stem
        tag = f"_{suffix}" if suffix else ""
        return self.cache_dir / f"{stem}_page_{page_num}{tag}.png"

    def get_page_count(self, pdf_path: str) -> int:
        """Get the number of pages in a PDF"""
        doc = fitz.open(str(pdf_path))
        count = len(doc)
        doc.close()
        return count

    def render_page(self, pdf_path: str, page_num: int, dpi: int = 200) -> str:
        """
        Render a full PDF page to PNG.

        Args:
            pdf_path: Path to the PDF file
            page_num: Page number (1-indexed)
            dpi: Resolution for rendering

        Returns:
            Path to the rendered PNG file
        """
        cache_path = self._cache_path(pdf_path, page_num)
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

    def render_title_block(self, pdf_path: str, page_num: int, dpi: int = 200) -> str:
        """
        Render just the title block (RED zone) — bottom-right corner.
        Contains: section, sheet number, location, drawing title, drawing number.

        Args:
            pdf_path: Path to the PDF file
            page_num: Page number (1-indexed)
            dpi: Resolution for rendering

        Returns:
            Path to the cropped title block PNG
        """
        cache_path = self._cache_path(pdf_path, page_num, "title")
        if cache_path.exists():
            return str(cache_path)

        # Render full page first
        full_path = self.render_page(pdf_path, page_num, dpi)
        img = Image.open(full_path)

        # Crop to title block region
        w, h = img.size
        left = int(w * TITLE_BLOCK_LEFT_RATIO)
        top = int(h * TITLE_BLOCK_TOP_RATIO)
        cropped = img.crop((left, top, w, h))
        cropped.save(str(cache_path), "PNG")

        return str(cache_path)

    def render_schematic_area(self, pdf_path: str, page_num: int, dpi: int = 200) -> str:
        """
        Render just the schematic area (GREEN zone) — everything above the title block.
        Contains: components, wires, connections, references.

        Args:
            pdf_path: Path to the PDF file
            page_num: Page number (1-indexed)
            dpi: Resolution for rendering

        Returns:
            Path to the cropped schematic area PNG
        """
        cache_path = self._cache_path(pdf_path, page_num, "schematic")
        if cache_path.exists():
            return str(cache_path)

        # Render full page first
        full_path = self.render_page(pdf_path, page_num, dpi)
        img = Image.open(full_path)

        # Crop to schematic area (everything above title block)
        w, h = img.size
        bottom = int(h * TITLE_BLOCK_TOP_RATIO)
        cropped = img.crop((0, 0, w, bottom))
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
