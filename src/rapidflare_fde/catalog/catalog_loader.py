"""Load the Excel catalog (the source of truth for the assistant).

Reads ``product_catalog.xlsx`` back into typed objects:

* ``specs``    – ``ProductSpecification`` models rebuilt from the Specifications sheet
                 (round-trips exactly with what the pipeline wrote; see tests);
* ``products`` – Products rows as ``{column: value}`` plus the per-cell source comments;
* ``attributes``, ``sources``, ``issues`` – rows as dicts.

No values are computed here; the loader only decodes the workbook conventions
("; "-joined lists, "k=v; k=v" qualifiers, blank = not stated).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from rapidflare_fde.catalog.schema import (
    Mode,
    ProductSpecification,
    Provenance,
    SourceRegion,
    ValueType,
)

REQUIRED_SHEETS = ("Products", "Specifications", "Attributes", "Sources", "Issues")
_CITE = re.compile(
    r"^Source: (?P<file>.+?) p\.(?P<page>\d+) \((?:table row (?P<row>\d+)|(?P<region>[a-z_]+))\)$"
)


class CatalogLoadError(Exception):
    pass


@dataclass(frozen=True)
class CellSource:
    """Provenance of one Products cell, decoded from its Excel comment."""

    source_file: str | None = None
    page: int | None = None
    table_row: int | None = None
    region: str | None = None
    note: str | None = None          # derivation text when the cell is not a direct citation

    def as_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v is not None}


def parse_cell_comment(text: str | None) -> CellSource | None:
    if not text:
        return None
    m = _CITE.match(text.strip())
    if m:
        row = int(m["row"]) if m["row"] else None
        return CellSource(m["file"], int(m["page"]), row, "table" if row else m["region"])
    return CellSource(note=text.removeprefix("Source: ").strip())


def _split(text: Any) -> list[str]:
    return [p for p in str(text).split("; ") if p != ""] if text not in (None, "") else []


def _qualifiers(text: Any) -> dict[str, str]:
    """'k=v; k=v'. A segment without '=' belongs to the previous value (values may contain '; ')."""
    out: dict[str, str] = {}
    last = None
    for seg in _split(text):
        if "=" in seg and re.match(r"^[a-z_]+=", seg):
            k, v = seg.split("=", 1)
            out[k], last = v, k
        elif last is not None:
            out[last] = f"{out[last]}; {seg}"
    return out


def _records(ws) -> list[dict[str, Any]]:
    header = [c.value for c in ws[1]]
    return [dict(zip(header, (c.value for c in row))) for row in ws.iter_rows(min_row=2)
            if any(c.value is not None for c in row)]


def _spec_from_row(r: dict[str, Any]) -> ProductSpecification:
    region = SourceRegion(r["source_region"])
    return ProductSpecification(
        product_id=r["product_id"], attribute_key=r["attribute_key"], mode=Mode(r["mode"]),
        spec_group=r["spec_group"] or "", attribute_raw=r["attribute_raw"],
        value_raw=str(r["value_raw"]), value_type=ValueType(r["value_type"]),
        value_num=r["value_num"], value_min=r["value_min"], value_max=r["value_max"],
        value_bool=r["value_bool"], value_text=None if r["value_text"] is None else str(r["value_text"]),
        value_list=_split(r["value_list"]) or None,
        value_parts=[float(x) for x in _split(r["value_parts"])] or None,
        unit=r["unit"], qualifiers=_qualifiers(r["qualifiers"]),
        provenance=Provenance(source_file=r["source_file"], page=r["page"], region=region,
                              table_row=r["table_row"], method=r["method"]),
        warnings=_split(r["warnings"]),
    )


@dataclass
class LoadedCatalog:
    path: Path
    products: list[dict[str, Any]]
    product_sources: dict[str, dict[str, CellSource]]     # product_id -> column -> source
    specs: list[ProductSpecification]
    attributes: list[dict[str, Any]]
    sources: list[dict[str, Any]]
    issues: list[dict[str, Any]]
    product_columns: list[str] = field(default_factory=list)
    column_docs: dict[str, str] = field(default_factory=dict)  # header comments


def load_catalog(path: str | Path) -> LoadedCatalog:
    path = Path(path)
    if not path.is_file():
        raise CatalogLoadError(f"catalog not found: {path}")
    try:
        wb = load_workbook(path)  # not read_only: comments are needed
    except Exception as exc:  # corrupt / not an xlsx
        raise CatalogLoadError(f"cannot open catalog {path}: {exc}") from exc
    missing = [s for s in REQUIRED_SHEETS if s not in wb.sheetnames]
    if missing:
        raise CatalogLoadError(f"catalog {path} is missing sheets: {missing}")

    ws = wb["Products"]
    header = [c.value for c in ws[1]]
    column_docs = {c.value: c.comment.text for c in ws[1] if c.comment}
    products, product_sources = [], {}
    for row in ws.iter_rows(min_row=2):
        rec = dict(zip(header, (c.value for c in row)))
        if rec.get("product_id") is None:
            continue
        products.append(rec)
        product_sources[rec["product_id"]] = {
            col: src for col, c in zip(header, row)
            if (src := parse_cell_comment(c.comment.text if c.comment else None))
        }
    try:
        specs = [_spec_from_row(r) for r in _records(wb["Specifications"])]
    except Exception as exc:
        raise CatalogLoadError(f"Specifications sheet is malformed: {exc}") from exc
    return LoadedCatalog(
        path=path, products=products, product_sources=product_sources, specs=specs,
        attributes=_records(wb["Attributes"]), sources=_records(wb["Sources"]),
        issues=_records(wb["Issues"]), product_columns=header, column_docs=column_docs,
    )
