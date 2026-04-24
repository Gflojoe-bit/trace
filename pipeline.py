#!/usr/bin/env python3
"""
TRACE PDF Pipeline — CLI Entry Point

Usage:
    python pipeline.py <pdf_path>                       # catalog only (RED zone)
    python pipeline.py <pdf_path> --schematic           # schematic text (GREEN zone)
    python pipeline.py <pdf_path> --all                 # both zones
    python pipeline.py <pdf_path> --dpi 500             # custom DPI
    python pipeline.py <pdf_path> --page 1              # process a single page (1-indexed)

Filter & annotate (paired with --schematic):
    python pipeline.py <pdf_path> --schematic --filter  # apply paragraph-split rules
    python pipeline.py <pdf_path> --schematic --annotate # draw every box (implies --filter)
    python pipeline.py <pdf_path> --schematic --output pipeline_500dpi --dpi 500 --filter --annotate

Environment:
    GOOGLE_VISION_API_KEY must be set for OCR to work, or have
    google_vision_api_key.py importable in CWD.
"""

import os
import sys
from pathlib import Path

from trace.pipeline import catalog_pdf, extract_schematic_text


def _usage_and_exit():
    print(__doc__)
    sys.exit(1)


def _maybe_load_api_key():
    """If GOOGLE_VISION_API_KEY isn't in the environment, try loading it
    from google_vision_api_key.py in CWD or the main repo."""
    if os.environ.get("GOOGLE_VISION_API_KEY"):
        return
    candidates = [
        Path("google_vision_api_key.py"),
        Path("/Users/josephgorenflo/Documents/traceagentmain/google_vision_api_key.py"),
    ]
    for p in candidates:
        if p.exists():
            import importlib.util
            spec = importlib.util.spec_from_file_location("gv_key", p)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            os.environ["GOOGLE_VISION_API_KEY"] = mod.GOOGLE_VISION_API_KEY
            return


def main():
    if len(sys.argv) < 2:
        _usage_and_exit()

    pdf_path = sys.argv[1]

    do_schematic = "--schematic" in sys.argv
    do_all = "--all" in sys.argv
    do_catalog = (not do_schematic) or do_all

    # --annotate implies --filter
    do_annotate = "--annotate" in sys.argv
    do_filter = ("--filter" in sys.argv) or do_annotate

    dpi = 500
    if "--dpi" in sys.argv:
        try:
            dpi = int(sys.argv[sys.argv.index("--dpi") + 1])
        except (IndexError, ValueError):
            print("Error: --dpi requires an integer value")
            sys.exit(1)

    output_dir = "extraction_results"
    if "--output" in sys.argv:
        try:
            output_dir = sys.argv[sys.argv.index("--output") + 1]
        except IndexError:
            print("Error: --output requires a path")
            sys.exit(1)

    knowledge_path = None
    if "--knowledge" in sys.argv:
        try:
            knowledge_path = sys.argv[sys.argv.index("--knowledge") + 1]
        except IndexError:
            print("Error: --knowledge requires a path")
            sys.exit(1)

    page = None
    if "--page" in sys.argv:
        try:
            page = int(sys.argv[sys.argv.index("--page") + 1])
        except (IndexError, ValueError):
            print("Error: --page requires an integer (1-indexed)")
            sys.exit(1)

    _maybe_load_api_key()

    if do_catalog:
        result = catalog_pdf(pdf_path, dpi=dpi, output_dir=output_dir, page=page)
        if "error" in result:
            print(f"\nError: {result['error']}")
            sys.exit(1)

    if do_schematic or do_all:
        result = extract_schematic_text(
            pdf_path,
            dpi=dpi,
            output_dir=output_dir,
            apply_paragraph_filter=do_filter,
            annotate_output=do_annotate,
            knowledge_path=knowledge_path,
            page=page,
        )
        if "error" in result:
            print(f"\nError: {result['error']}")
            sys.exit(1)


if __name__ == "__main__":
    main()
