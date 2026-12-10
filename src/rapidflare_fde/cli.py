"""Command-line entry point for the ingestion pipeline.

    python scripts/run_ingestion.py --input data/input/fde-datasheets.zip
    python scripts/run_ingestion.py --input data/extracted/datasheets/
    python scripts/run_ingestion.py --input <zip|dir> --output data/output/custom_catalog.xlsx

Exit codes
    0  success, no error-severity issues (warnings allowed)
    1  invalid input or configuration
    2  pipeline completed, but the catalog has error-severity issues
    3  unexpected pipeline failure or output could not be written

The CLI only validates arguments, prepares inputs and reports. All ingestion
logic lives in ``build_catalog`` and ``write_workbook``.
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Sequence

from rapidflare_fde import __version__

EXIT_OK, EXIT_INPUT, EXIT_VALIDATION, EXIT_FAILURE = 0, 1, 2, 3
DEFAULT_OUTPUT = Path("data/output/product_catalog.xlsx")
DEFAULT_EXTRACT_DIR = Path("data/extracted")

log = logging.getLogger("rapidflare_fde")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="run_ingestion",
        description="Turn datasheet PDFs into a six-sheet Excel product catalog "
                    "(deterministic; no LLM calls).",
    )
    p.add_argument("--input", required=True, type=Path,
                   help="ZIP archive of datasheet PDFs, or a directory containing PDFs")
    p.add_argument("--output", type=Path, default=DEFAULT_OUTPUT,
                   help=f"output .xlsx path (default: {DEFAULT_OUTPUT})")
    p.add_argument("--extract-dir", type=Path, default=DEFAULT_EXTRACT_DIR,
                   help=f"where ZIP input is extracted (default: {DEFAULT_EXTRACT_DIR})")
    p.add_argument("--log-level", default="INFO",
                   choices=["DEBUG", "INFO", "WARNING", "ERROR"], help="console log level")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def _configure_logging(level: str) -> None:
    root = logging.getLogger("rapidflare_fde")
    root.handlers.clear()
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S"))
    root.addHandler(handler)
    root.setLevel(level)
    root.propagate = False


def _validate_output(path: Path) -> None:
    from rapidflare_fde.ingestion.inputs import InputError

    if path.suffix.lower() != ".xlsx":
        raise InputError(f"--output must be an .xlsx file: {path}")


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    _configure_logging(args.log_level)
    started = time.perf_counter()

    # Imported here so --help/--version stay fast and import errors map to exit 3.
    from rapidflare_fde.ingestion.inputs import InputError, resolve_inputs

    log.info("rapidflare-fde ingestion v%s", __version__)
    try:
        _validate_output(args.output)
        pdfs = resolve_inputs(args.input, args.extract_dir)
    except InputError as exc:
        log.error("invalid input: %s", exc)
        return EXIT_INPUT

    try:
        from rapidflare_fde.ingestion.excel_writer import write_workbook
        from rapidflare_fde.ingestion.pipeline import build_catalog

        catalog = build_catalog(pdfs)
    except Exception:
        log.exception("pipeline failed unexpectedly")
        return EXIT_FAILURE

    try:
        out = write_workbook(catalog, args.output)
    except Exception:
        log.exception("could not write workbook to %s", args.output)
        return EXIT_FAILURE

    status = Counter(s.status.value for s in catalog.sources)
    regions = Counter(s.provenance.region.value for s in catalog.specs)
    sev = catalog.severity_counts()
    for s in catalog.sources:
        if s.status.value == "failed":
            log.warning("FAILED PDF: %s (%s)", s.source_file, s.error)
    log.info("PDFs: %d processed (%d ok, %d with warnings, %d failed)",
             len(catalog.sources), status["ok"], status["warning"], status["failed"])
    log.info("products: %d | specifications: %d (table %d, summary %d)",
             len(catalog.products), len(catalog.specs), regions["table"], regions["summary"])
    log.info("issues: %d error, %d warning, %d info", sev["error"], sev["warning"], sev["info"])
    log.info("workbook: %s", out.resolve())
    log.info("done in %.1fs", time.perf_counter() - started)

    if sev["error"]:
        log.error("catalog has %d error-severity issue(s); see the Issues sheet", sev["error"])
        return EXIT_VALIDATION
    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
