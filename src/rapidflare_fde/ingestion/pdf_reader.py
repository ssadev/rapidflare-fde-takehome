"""PDF reading (docs/extraction_strategy.md sections 2.1–2.3).

``read_pdf`` never raises for document problems. A file that cannot be read
comes back as a ``RawDocument`` with ``error`` set and an error-severity issue,
so the pipeline can record it instead of losing the product.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

import pdfplumber

from rapidflare_fde.catalog.schema import Severity
from rapidflare_fde.ingestion.issues import IssueDraft
from rapidflare_fde.ingestion.normalizer import clean
from rapidflare_fde.ingestion.table_extractor import (
    NO_TABLE_FOUND,
    RawRow,
    extract_page_tables,
    merge_continuations,
)

PDF_OPEN_FAILED = "PDF_OPEN_FAILED"
MISSING_PRODUCT_NAME = "MISSING_PRODUCT_NAME"
SUMMARY_NOT_FOUND = "SUMMARY_NOT_FOUND"
LAYOUT_FALLBACK_USED = "LAYOUT_FALLBACK_USED"

SECTION_HEADING = "specifications"
_CHUNK = 1 << 16


def sha256_file(path: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    size = 0
    with path.open("rb") as f:
        while chunk := f.read(_CHUNK):
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


@dataclass(frozen=True)
class TextLine:
    text: str
    size: float  # dominant font size of the line (rounded to 0.1 pt)


@dataclass
class RawDocument:
    path: Path
    source_file: str
    sha256: str
    size_bytes: int
    page_count: int | None = None
    metadata: dict[str, str] = field(default_factory=dict)
    title_text: str | None = None
    title_page: int | None = None
    summary_text: str | None = None
    summary_page: int | None = None
    rows: list[RawRow] = field(default_factory=list)
    tables_per_page: list[int] = field(default_factory=list)
    page_texts: dict[int, str] = field(default_factory=dict)  # cleaned text per page (provenance checks)
    issues: list[IssueDraft] = field(default_factory=list)
    error: str | None = None

    @property
    def failed(self) -> bool:
        return self.error is not None

    @property
    def pdf_title(self) -> str | None:
        return self.metadata.get("Title") or None

    @property
    def pdf_producer(self) -> str | None:
        return self.metadata.get("Producer") or None


def split_title_summary(lines: Sequence[TextLine]) -> tuple[str | None, str | None, list[IssueDraft]]:
    """Separate title and summary from the text lines above the first table.

    Primary method: the title is the line(s) in the largest font. The summary is
    every line after the title and before the 'Specifications' heading.
    Fallback (all lines the same size): first line = title, plus a warning.
    """
    issues: list[IssueDraft] = []
    lines = [ln for ln in lines if clean(ln.text)]
    if not lines:
        return None, None, issues

    heading_idx = next(
        (i for i, ln in enumerate(lines) if clean(ln.text).casefold() == SECTION_HEADING), None
    )
    body = lines[:heading_idx] if heading_idx is not None else lines
    if not body:
        return None, None, issues

    sizes = {ln.size for ln in body}
    if len(sizes) > 1:
        top = max(sizes)
        title_lines = [ln for ln in body if ln.size == top]
        rest = [ln for ln in body if ln.size != top]
    else:
        issues.append(IssueDraft(
            LAYOUT_FALLBACK_USED,
            "title font not distinguishable; first line used as title",
            severity=Severity.WARNING, page=1,
        ))
        title_lines, rest = body[:1], body[1:]

    title = clean(" ".join(ln.text for ln in title_lines)) or None
    summary = clean(" ".join(ln.text for ln in rest)) or None
    return title, summary, issues


def _line_size(chars: Sequence[dict[str, Any]]) -> float:
    sizes = Counter(round(float(c["size"]), 1) for c in chars if str(c.get("text", "")).strip())
    return sizes.most_common(1)[0][0] if sizes else 0.0


def _header_lines(page: Any, table_top: float | None) -> list[TextLine]:
    region = page.crop((0, 0, page.width, table_top)) if table_top else page
    return [
        TextLine(ln["text"], _line_size(ln["chars"]))
        for ln in region.extract_text_lines(return_chars=True, strip=True)
    ]


def _metadata(raw: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in sorted(raw.items()):
        if isinstance(v, bytes):
            v = v.decode("utf-8", errors="replace")
        out[str(k)] = clean(str(v))
    return out


def read_pdf(path: Path) -> RawDocument:
    """Read one datasheet: fingerprint, metadata, title, summary and all table rows."""
    path = Path(path)
    sha, size = sha256_file(path)
    doc = RawDocument(path=path, source_file=path.name, sha256=sha, size_bytes=size)

    def fail(message: str) -> RawDocument:
        doc.error = message
        doc.issues.append(IssueDraft(PDF_OPEN_FAILED, message, severity=Severity.ERROR))
        return doc

    with path.open("rb") as f:
        if f.read(5) != b"%PDF-":
            return fail("file does not start with a PDF header")

    try:
        pdf = pdfplumber.open(path)
    except Exception as exc:  # pdfminer raises many exception types for bad files
        return fail(f"cannot open PDF: {type(exc).__name__}: {exc}")

    try:
        with pdf:
            doc.page_count = len(pdf.pages)
            doc.metadata = _metadata(pdf.metadata or {})
            if doc.page_count == 0:
                return fail("PDF has no pages")

            rows: list[RawRow] = []
            for page in pdf.pages:
                doc.page_texts[page.page_number] = clean(page.extract_text() or "")
                page_rows, page_issues, n_tables, top = extract_page_tables(page)
                doc.tables_per_page.append(n_tables)
                rows += page_rows
                doc.issues += page_issues
                if page.page_number == 1:
                    title, summary, hdr_issues = split_title_summary(_header_lines(page, top))
                    doc.issues += hdr_issues
                    doc.title_text, doc.summary_text = title, summary
                    doc.title_page = 1 if title else None
                    doc.summary_page = 1 if summary else None

            doc.rows, merge_issues = merge_continuations(rows)
            doc.issues += merge_issues
    except Exception as exc:
        return fail(f"error while reading PDF: {type(exc).__name__}: {exc}")

    if doc.tables_per_page and doc.tables_per_page[0] == 0:
        doc.issues.append(IssueDraft(
            NO_TABLE_FOUND, "no specification table found on page 1",
            severity=Severity.ERROR, page=1,
        ))
    if not doc.title_text:
        doc.issues.append(IssueDraft(
            MISSING_PRODUCT_NAME, "no product title found on page 1",
            severity=Severity.ERROR, page=1,
        ))
    if not doc.summary_text:
        doc.issues.append(IssueDraft(
            SUMMARY_NOT_FOUND, "no summary paragraph found above the specification table",
            severity=Severity.INFO, page=1,
        ))
    return doc
