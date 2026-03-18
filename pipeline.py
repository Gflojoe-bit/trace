#!/usr/bin/env python3
"""
TRACE PDF Pipeline — CLI Entry Point

Usage:
    python pipeline.py <pdf_path>                    # catalog only (RED zone)
    python pipeline.py <pdf_path> --schematic        # schematic text (GREEN zone)
    python pipeline.py <pdf_path> --all              # both zones
    python pipeline.py <pdf_path> --dpi 300          # custom DPI
"""

import sys
from trace.pipeline import catalog_pdf, extract_schematic_text


def main():
    if len(sys.argv) < 2:
        print("Usage: python pipeline.py <pdf_path> [--schematic] [--all] [--dpi 200]")
        print()
        print("Modes:")
        print("  (default)     Catalog only — extract title block (RED zone)")
        print("  --schematic   Extract all text from schematic area (GREEN zone)")
        print("  --all         Both catalog and schematic extraction")
        print()
        print("Options:")
        print("  --dpi N       Render resolution (default: 200)")
        sys.exit(1)

    pdf_path = sys.argv[1]

    # Parse flags
    do_schematic = "--schematic" in sys.argv
    do_all = "--all" in sys.argv
    do_catalog = not do_schematic or do_all  # catalog by default unless --schematic only

    dpi = 200
    if "--dpi" in sys.argv:
        try:
            dpi = int(sys.argv[sys.argv.index("--dpi") + 1])
        except (IndexError, ValueError):
            print("Error: --dpi requires an integer value")
            sys.exit(1)

    # Run requested pipelines
    if do_catalog:
        result = catalog_pdf(pdf_path, dpi=dpi)
        if "error" in result:
            print(f"\nError: {result['error']}")
            sys.exit(1)

    if do_schematic or do_all:
        result = extract_schematic_text(pdf_path, dpi=dpi)
        if "error" in result:
            print(f"\nError: {result['error']}")
            sys.exit(1)


if __name__ == "__main__":
    main()
