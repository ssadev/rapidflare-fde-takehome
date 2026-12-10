"""Write the six-sheet Excel catalog (docs/catalog_schema.md) with openpyxl.

Sheets, in order: Products, Specifications, Attributes, Sources, Issues, README.

Conventions: empty cell = not stated; numbers are numeric cells (ints stay ints);
lists are joined with "; "; qualifiers/details are rendered as "k=v; k=v".
Each populated Products cell carries a comment with its source (page/row or derivation).
Output content is deterministic. There is no timestamp anywhere, and workbook
created/modified properties are pinned.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Iterable, Sequence

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from rapidflare_fde.catalog.schema import ExtractionIssue, ProductSpecification, SourceDocument
from rapidflare_fde.ingestion.attribute_registry import REGISTRY
from rapidflare_fde.ingestion.pipeline import Catalog
from rapidflare_fde.ingestion.products_view import PRODUCT_COLUMN_GROUPS, PRODUCT_COLUMNS

SHEETS = ("Products", "Specifications", "Attributes", "Sources", "Issues", "README")

SPEC_COLUMNS = [
    "product_id", "attribute_key", "mode", "spec_group", "attribute_raw", "value_raw",
    "value_type", "value_num", "value_min", "value_max", "value_bool", "value_text",
    "value_list", "value_parts", "unit", "qualifiers", "source_file", "page", "source_region",
    "table_row", "method", "warnings",
]
ATTRIBUTE_COLUMNS = [
    "attribute_key", "display_name", "spec_group", "raw_labels", "value_type", "canonical_unit",
    "metric_family", "applies_to", "products_column", "coverage", "description",
]
SOURCE_COLUMNS = [
    "source_file", "sha256", "size_bytes", "page_count", "pdf_title_meta", "pdf_producer",
    "product_id", "title_text", "summary_page", "table_rows", "specs_written", "issues_error",
    "issues_warning", "issues_info", "status", "error",
]
ISSUE_COLUMNS = [
    "issue_id", "severity", "code", "product_id", "source_file", "page", "attribute_key",
    "message", "suggested_action", "details",
]

AUTHOR = "rapidflare-fde"
PINNED_TIME = datetime(2026, 1, 1)
HEADER_FONT = Font(bold=True, color="FFFFFF")
HEADER_FILL = PatternFill("solid", fgColor="1F3864")
GROUP_FILL = PatternFill("solid", fgColor="D9E1F2")
SEVERITY_FILL = {
    "error": PatternFill("solid", fgColor="F8CBAD"),
    "warning": PatternFill("solid", fgColor="FFE699"),
}
WRAP_COLUMNS = {"summary", "message", "description", "suggested_action", "details", "value_raw",
                "attribute_raw", "raw_labels"}
MAX_WIDTH = 60

# Header descriptions for Products columns that are not registry-backed.
_IDENTITY_DOCS = {
    "product_id": "Stable ID derived from the PDF filename.",
    "display_name": "Manufacturer + product name.",
    "product_name": "Product title as printed on the datasheet.",
    "manufacturer": "Manufacturer (spec table, else PDF metadata, else filename; see comment).",
    "category": "System-on-Module, Developer Kit, Board Kit or Edge AI System (partner system).",
    "compute_module_product_id": "Catalog product_id of the module named in Compute Modules "
                                 "(exact name match only).",
    "module_relationship": "is_module / linked / not_in_catalog / family_only / not_stated.",
    "module_family_candidates": "Same-family catalog modules when only a family is stated. "
                                "Candidates only, not confirmed.",
    "ai_tops_basis": "Precision/sparsity of the TOPS figures, only where the datasheet states it.",
    "source_file": "Input PDF filename.",
    "pages": "PDF page count.",
    "summary": "Datasheet summary paragraph, verbatim.",
    "issue_count": "Number of error + warning issues for this product (see Issues).",
}


# ------------------------------------------------------------------ helpers

def cell_value(v: Any) -> Any:
    """Convert a model value to an Excel cell value. None stays empty."""
    if v is None:
        return None
    if isinstance(v, Enum):
        return v.value
    if isinstance(v, bool | int | float | str):
        return v if v != "" else None
    if isinstance(v, dict):
        return "; ".join(f"{k}={cell_value(x)}" for k, x in v.items()) or None
    if isinstance(v, list | tuple | set | frozenset):
        items = sorted(v, key=str) if isinstance(v, set | frozenset) else list(v)
        return "; ".join(str(cell_value(x)) for x in items) or None
    return str(v)


def _write_table(ws: Worksheet, columns: Sequence[str], rows: Iterable[Sequence[Any]],
                 freeze: str = "A2") -> None:
    ws.append(list(columns))
    for c in ws[1]:
        c.font, c.fill = HEADER_FONT, HEADER_FILL
        c.alignment = Alignment(vertical="top", wrap_text=True)
    for row in rows:
        ws.append([cell_value(v) for v in row])
    ws.freeze_panes = freeze
    ws.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{max(ws.max_row, 1)}"
    _autosize(ws, columns)


def _autosize(ws: Worksheet, columns: Sequence[str]) -> None:
    for idx, name in enumerate(columns, 1):
        letter = get_column_letter(idx)
        longest = max((len(str(c.value)) for c in ws[letter][1:] if c.value is not None), default=0)
        width = min(max(len(name) + 2, longest + 2, 8), MAX_WIDTH)
        ws.column_dimensions[letter].width = width
        if name in WRAP_COLUMNS:
            for c in ws[letter][1:]:
                c.alignment = Alignment(vertical="top", wrap_text=True)


def _comment(text: str) -> Comment:
    c = Comment(text, AUTHOR)
    c.width, c.height = 320, 80
    return c


# ------------------------------------------------------------------ sheets

def _products_sheet(ws: Worksheet, catalog: Catalog) -> None:
    rows = [[p.columns.get(c) for c in PRODUCT_COLUMNS] for p in catalog.products]
    _write_table(ws, PRODUCT_COLUMNS, rows, freeze="C2")
    col_doc = _column_docs()
    for idx, name in enumerate(PRODUCT_COLUMNS, 1):
        if name in col_doc:
            ws.cell(row=1, column=idx).comment = _comment(col_doc[name])
    for r, product in enumerate(catalog.products, 2):
        for idx, name in enumerate(PRODUCT_COLUMNS, 1):
            text = product.comment(name)
            if text and product.columns.get(name) is not None:
                ws.cell(row=r, column=idx).comment = _comment(f"Source: {text}")


def _column_docs() -> dict[str, str]:
    from rapidflare_fde.ingestion.products_view import registry_column_map

    docs = dict(_IDENTITY_DOCS)
    for col, (key, mode, bound) in registry_column_map().items():
        d = REGISTRY[key]
        unit = f" [{d.canonical_unit}]" if d.canonical_unit else ""
        extra = f" ({mode.value} mode{', ' + bound if bound else ''})" if (
            mode.value != "base" or bound) else ""
        docs.setdefault(col, f"{d.display_name}{extra}{unit}. {d.description}")
    group_of = {c: g for g, cols in PRODUCT_COLUMN_GROUPS.items() for c in cols}
    return {c: f"[{group_of[c]}] {t}" for c, t in docs.items() if c in group_of}


def _spec_row(s: ProductSpecification) -> list[Any]:
    p = s.provenance
    return [s.product_id, s.attribute_key, s.mode, s.spec_group, s.attribute_raw, s.value_raw,
            s.value_type, s.value_num, s.value_min, s.value_max, s.value_bool, s.value_text,
            s.value_list, s.value_parts, s.unit, s.qualifiers, p.source_file, p.page, p.region,
            p.table_row, p.method, s.warnings]


def _attribute_rows(specs: list[ProductSpecification]) -> list[list[Any]]:
    coverage: dict[str, set[str]] = defaultdict(set)
    for s in specs:
        coverage[s.attribute_key].add(s.product_id)
    rows = []
    for d in REGISTRY.values():
        labels = [f"{label} [{mode.value}]" if mode.value != "base" else label
                  for label, mode in d.raw_labels.items()] or ["(summary-derived)"]
        cols = []
        for mode, col in d.product_columns.items():
            cols += [col.format(bound=b) for b in ("min", "max")] if "{bound}" in col else [col]
        rows.append([d.key, d.display_name, d.spec_group, labels, d.value_type, d.canonical_unit,
                     d.metric_family, sorted(c.value for c in d.applies_to), cols,
                     len(coverage.get(d.key, ())), d.description])
    for key in sorted(k for k in coverage if k not in REGISTRY):
        raw = sorted({s.attribute_raw for s in specs if s.attribute_key == key})
        rows.append([key, raw[0], None, raw, "text", None, None, None, None,
                     len(coverage[key]), "Unmapped label kept as text; add it to the registry."])
    return rows


def _source_row(s: SourceDocument) -> list[Any]:
    return [getattr(s, c) for c in SOURCE_COLUMNS]


def _issue_row(i: ExtractionIssue) -> list[Any]:
    return [getattr(i, c) for c in ISSUE_COLUMNS]


def _issues_sheet(ws: Worksheet, issues: list[ExtractionIssue]) -> None:
    _write_table(ws, ISSUE_COLUMNS, (_issue_row(i) for i in issues))
    sev_col = ISSUE_COLUMNS.index("severity") + 1
    for r in range(2, ws.max_row + 1):
        fill = SEVERITY_FILL.get(ws.cell(row=r, column=sev_col).value)
        if fill:
            ws.cell(row=r, column=sev_col).fill = fill


def _readme_rows(catalog: Catalog) -> list[tuple[str, Any]]:
    sev = catalog.severity_counts()
    regions = defaultdict(int)
    for s in catalog.specs:
        regions[s.provenance.region.value] += 1
    return [
        ("Title", "Product catalog generated from manufacturer datasheets"),
        ("Generator", f"rapidflare-fde ingestion pipeline v{catalog.pipeline_version} "
                      "(deterministic; no LLM between PDF and Excel)"),
        ("Input fingerprint", catalog.input_fingerprint),
        ("Source PDFs", len(catalog.sources)),
        ("Products", len(catalog.products)),
        ("Specifications", len(catalog.specs)),
        ("  from spec tables", regions.get("table", 0)),
        ("  from summary paragraphs", regions.get("summary", 0)),
        ("Issues (error / warning / info)", f"{sev['error']} / {sev['warning']} / {sev['info']}"),
        ("", ""),
        ("SHEET", "PURPOSE"),
        ("Products", "One row per product with curated, typed columns for filtering and comparison. "
                     "Generated from Specifications + identity resolution; never edited by hand. "
                     "Hover a cell to see its source (file, page, table row) or how it was derived. "
                     "Hover a header for the column's meaning and unit."),
        ("Specifications", "Source of truth: one row per product x attribute x mode, with the exact "
                           "printed text (value_raw), the normalised value, unit, and full provenance "
                           "(source_file, page, table_row, source_region, method)."),
        ("Attributes", "Dictionary of attribute keys: meaning, type, canonical unit, comparability "
                       "family, which Products column they feed, and coverage."),
        ("Sources", "One row per input PDF: SHA-256, metadata, rows extracted, issue counts, status. "
                    "A PDF that failed to parse still appears here."),
        ("Issues", "Validation and extraction findings with severity (error / warning / info), "
                   "location and a suggested action."),
        ("", ""),
        ("CONVENTION", "MEANING"),
        ("Empty cell", "Not stated in the datasheet. Never zero, never 'No'. An explicit 0 is printed as 0."),
        ("Base vs Super", "Super-mode values are separate rows (mode=super) and separate *_super columns. "
                          "They are never copied from base."),
        ("Comparability", "Compare values only within the same metric_family (Attributes sheet): "
                          "INT8 TOPS, FP4 TFLOPS and FP32 TFLOPS are different metrics. Module TTP, "
                          "junction (Tj) and device ambient temperatures are different metrics."),
        ("Source region", "table = spec table row; summary = datasheet summary paragraph "
                          "(regex rule S01–S11). The table is authoritative when both exist."),
        ("Lists", "Multiple values are joined with '; '."),
        ("Module relationship", "linked = exact module named and present in this catalog; "
                                "family_only = only the family is stated (candidates are not confirmed)."),
    ]


def build_workbook(catalog: Catalog) -> Workbook:
    wb = Workbook()
    wb.remove(wb.active)
    wb.properties.creator = AUTHOR
    wb.properties.created = PINNED_TIME
    wb.properties.modified = PINNED_TIME
    wb.properties.title = "Product catalog"

    _products_sheet(wb.create_sheet("Products"), catalog)
    specs = sorted(catalog.specs, key=lambda s: s.product_id)  # stable: keeps per-product order
    _write_table(wb.create_sheet("Specifications"), SPEC_COLUMNS, (_spec_row(s) for s in specs),
                 freeze="C2")
    _write_table(wb.create_sheet("Attributes"), ATTRIBUTE_COLUMNS, _attribute_rows(catalog.specs),
                 freeze="B2")
    _write_table(wb.create_sheet("Sources"), SOURCE_COLUMNS,
                 (_source_row(s) for s in sorted(catalog.sources, key=lambda s: s.source_file)),
                 freeze="B2")
    _issues_sheet(wb.create_sheet("Issues"), catalog.issues)

    ws = wb.create_sheet("README")
    for item, text in _readme_rows(catalog):
        ws.append([item, text])
        if item.isupper() and item:
            for c in ws[ws.max_row]:
                c.font, c.fill = Font(bold=True), GROUP_FILL
    ws["A1"].font = Font(bold=True, size=13)
    ws.column_dimensions["A"].width = 34
    ws.column_dimensions["B"].width = 110
    for row in ws.iter_rows():
        for c in row:
            c.alignment = Alignment(vertical="top", wrap_text=True)
    return wb


def write_workbook(catalog: Catalog, path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    build_workbook(catalog).save(path)
    return path
