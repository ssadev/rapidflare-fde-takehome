#!/usr/bin/env python3
"""Run the datasheet ingestion pipeline: PDFs (ZIP or directory) -> Excel catalog.

Usage:
    python scripts/run_ingestion.py --input data/input/fde-datasheets.zip
    python scripts/run_ingestion.py --input data/extracted/datasheets/
    python scripts/run_ingestion.py --input data/input/fde-datasheets.zip \
        --output data/output/custom_catalog.xlsx

See ``rapidflare_fde.cli`` for options and exit codes.
"""

import sys
from pathlib import Path

try:
    from rapidflare_fde.cli import main
except ModuleNotFoundError:  # running from a checkout without `pip install -e .`
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from rapidflare_fde.cli import main

if __name__ == "__main__":
    sys.exit(main())
