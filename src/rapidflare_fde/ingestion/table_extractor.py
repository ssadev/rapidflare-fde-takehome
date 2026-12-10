"""Specification table extraction (docs/extraction_strategy.md section 2.3).

pdfplumber finds tables from their ruling lines, so a wrapped cell stays one cell
(its lines come back joined by "\n"). The pure functions below turn those raw
cells into ``RawRow`` objects with page + row provenance. They are kept separate
from pdfplumber so they can be unit-tested without PDFs.

Rows are never dropped silently: every skipped or repaired row produces an
``IssueDraft``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from rapidflare_fde.catalog.schema import Severity
from rapidflare_fde.ingestion.issues import IssueDraft
from rapidflare_fde.ingestion.normalizer import clean

TABLE_SETTINGS: dict[str, Any] = {"vertical_strategy": "lines", "horizontal_strategy": "lines"}
HEADER = ("spec type", "attribute", "value")

NO_TABLE_FOUND = "NO_TABLE_FOUND"
MULTIPLE_TABLES_ON_PAGE = "MULTIPLE_TABLES_ON_PAGE"
TABLE_SHAPE_UNEXPECTED = "TABLE_SHAPE_UNEXPECTED"
ROW_SPLIT_ACROSS_PAGES = "ROW_SPLIT_ACROSS_PAGES"


@dataclass(frozen=True)
class RawRow:
    """One specification row as printed, with provenance.

    ``raw_cells`` keeps pdfplumber's text exactly (wrapped lines joined by "\n").
    The cleaned fields only join wrapped lines and collapse whitespace.
    """

    page: int
    table_row: int                 # 1-based data-row index on this page (header excluded)
    spec_group: str
    attribute: str
    value: str
    raw_cells: tuple[str, ...]


def is_header(cells: Sequence[str]) -> bool:
    return tuple(clean(c).casefold() for c in cells) == HEADER


def rows_from_table(
    page: int, table: Sequence[Sequence[str | None]], start_index: int = 0
) -> tuple[list[RawRow], list[IssueDraft]]:
    """Convert one extracted table (list of cell lists) into RawRows.

    * header rows are skipped wherever they appear (the header repeats on page 2);
    * a row with empty Spec type + Attribute but a value is a *continuation*. It is
      returned with empty group/attribute so ``merge_continuations`` can attach it;
    * rows of the wrong width or without attribute/value are reported, never silently dropped.
    """
    rows: list[RawRow] = []
    issues: list[IssueDraft] = []
    index = start_index
    for cells_in in table:
        cells = tuple("" if c is None else str(c) for c in cells_in)
        if is_header(cells):
            continue
        if not any(clean(c) for c in cells):
            continue  # fully blank ruling artefact: nothing to lose
        if len(cells) != 3:
            issues.append(IssueDraft(
                TABLE_SHAPE_UNEXPECTED, f"row has {len(cells)} cells, expected 3; row skipped",
                severity=Severity.WARNING, page=page, details={"cells": " | ".join(cells)},
            ))
            continue
        group, attribute, value = (clean(c) for c in cells)
        index += 1
        if not value:
            issues.append(IssueDraft(
                TABLE_SHAPE_UNEXPECTED, f"row {index} has an empty Value cell; row skipped",
                severity=Severity.WARNING, page=page, details={"cells": " | ".join(cells)},
            ))
            continue
        if attribute and not group:
            issues.append(IssueDraft(
                TABLE_SHAPE_UNEXPECTED, f"row {index} has an empty Spec type cell; kept",
                severity=Severity.WARNING, page=page, details={"attribute": attribute},
            ))
        if group and not attribute:
            issues.append(IssueDraft(
                TABLE_SHAPE_UNEXPECTED, f"row {index} has an empty Attribute cell; row skipped",
                severity=Severity.WARNING, page=page, details={"cells": " | ".join(cells)},
            ))
            continue
        rows.append(RawRow(page, index, group, attribute, value, cells))
    return rows, issues


def merge_continuations(rows: list[RawRow]) -> tuple[list[RawRow], list[IssueDraft]]:
    """Attach continuation rows (no group, no attribute) to the preceding row.

    This covers a row that was split by a page break. The merged row keeps the
    provenance of the row where it starts.
    """
    out: list[RawRow] = []
    issues: list[IssueDraft] = []
    for r in rows:
        if r.spec_group or r.attribute:
            out.append(r)
            continue
        if not out:
            issues.append(IssueDraft(
                TABLE_SHAPE_UNEXPECTED, "continuation row with no preceding row; row skipped",
                severity=Severity.WARNING, page=r.page, details={"value": r.value},
            ))
            continue
        prev = out[-1]
        out[-1] = RawRow(prev.page, prev.table_row, prev.spec_group, prev.attribute,
                         f"{prev.value} {r.value}", prev.raw_cells + r.raw_cells)
        issues.append(IssueDraft(
            ROW_SPLIT_ACROSS_PAGES,
            f"value continued on page {r.page}; merged into row starting on page {prev.page}",
            severity=Severity.WARNING, page=prev.page,
            details={"attribute": prev.attribute, "continuation": r.value},
        ))
    return out, issues


def extract_page_tables(page: Any) -> tuple[list[RawRow], list[IssueDraft], int, float | None]:
    """Extract all spec tables on a pdfplumber page.

    Returns (rows, issues, table_count, top_of_first_table). Tables are processed
    top to bottom, and row numbering continues across tables on the same page.
    """
    tables = sorted(page.find_tables(TABLE_SETTINGS), key=lambda t: (t.bbox[1], t.bbox[0]))
    issues: list[IssueDraft] = []
    if len(tables) > 1:
        issues.append(IssueDraft(
            MULTIPLE_TABLES_ON_PAGE, f"{len(tables)} tables on page; all processed top to bottom",
            severity=Severity.WARNING, page=page.page_number,
        ))
    rows: list[RawRow] = []
    for t in tables:
        new_rows, new_issues = rows_from_table(page.page_number, t.extract(), start_index=len(rows))
        rows += new_rows
        issues += new_issues
    top = tables[0].bbox[1] if tables else None
    return rows, issues, len(tables), top
