"""Pipeline orchestration: PDFs -> Catalog (all six sheets' data).

``build_catalog`` is the library entry point. The CLI (``scripts/run_ingestion.py``),
including zip input, is added separately. Every PDF is processed even if others fail;
a failed PDF still yields a Sources row, an identity (from the filename) and its issues.
"""

from __future__ import annotations

import hashlib
import logging
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from rapidflare_fde import __version__
from rapidflare_fde.catalog.schema import (
    ExtractionIssue,
    Product,
    ProductIdentity,
    ProductSpecification,
    Severity,
    SourceDocument,
    SourceStatus,
)
from rapidflare_fde.ingestion.issues import IssueDraft
from rapidflare_fde.ingestion.pdf_reader import RawDocument, read_pdf
from rapidflare_fde.ingestion.product_parser import check_duplicates, link_modules, resolve_identity
from rapidflare_fde.ingestion.products_view import DocInfo, build_products
from rapidflare_fde.ingestion.spec_assembler import assemble_product
from rapidflare_fde.ingestion.validator import (
    VALIDATOR_OWNED_CODES,
    ValidationInput,
    validate_catalog,
)

log = logging.getLogger(__name__)

SEVERITY_ORDER = {Severity.ERROR: 0, Severity.WARNING: 1, Severity.INFO: 2}


@dataclass
class Catalog:
    sources: list[SourceDocument]
    identities: list[ProductIdentity]
    specs: list[ProductSpecification]
    products: list[Product]
    issues: list[ExtractionIssue]
    docs: dict[str, DocInfo] = field(default_factory=dict)
    pipeline_version: str = __version__

    @property
    def input_fingerprint(self) -> str:
        """SHA-256 over the sorted input file hashes; identifies the input set."""
        h = hashlib.sha256()
        for s in sorted(self.sources, key=lambda s: s.source_file):
            h.update(f"{s.source_file}:{s.sha256}\n".encode())
        return h.hexdigest()

    def severity_counts(self) -> dict[str, int]:
        c = Counter(i.severity.value for i in self.issues)
        return {s.value: c.get(s.value, 0) for s in Severity}


def _to_issues(drafts: list[tuple[str | None, str, IssueDraft]]) -> list[ExtractionIssue]:
    seq: Counter[tuple[str, str]] = Counter()
    out = []
    for pid, src, d in drafts:
        seq[(src, d.code)] += 1
        out.append(d.to_issue(seq[(src, d.code)], product_id=pid, source_file=src))
    return out


def _source_row(doc: RawDocument, pid: str, n_specs: int, counts: Counter[str]) -> SourceDocument:
    if doc.failed:
        status = SourceStatus.FAILED
    elif counts["error"] or counts["warning"]:
        status = SourceStatus.WARNING
    else:
        status = SourceStatus.OK
    return SourceDocument(
        source_file=doc.source_file, sha256=doc.sha256, size_bytes=doc.size_bytes,
        page_count=doc.page_count, pdf_title_meta=doc.pdf_title, pdf_producer=doc.pdf_producer,
        product_id=pid, title_text=doc.title_text, summary_page=doc.summary_page,
        table_rows=len(doc.rows), specs_written=n_specs, issues_error=counts["error"],
        issues_warning=counts["warning"], issues_info=counts["info"], status=status,
        error=doc.error,
    )


def build_catalog(pdf_paths: list[Path]) -> Catalog:
    paths = sorted((Path(p) for p in pdf_paths), key=lambda p: p.name)
    docs: list[RawDocument] = []
    for n, path in enumerate(paths, 1):
        doc = read_pdf(path)
        docs.append(doc)
        if doc.failed:
            log.warning("[%2d/%d] %s FAILED: %s", n, len(paths), doc.source_file, doc.error)
        else:
            log.info("[%2d/%d] %s pages=%d table_rows=%d", n, len(paths), doc.source_file,
                     doc.page_count, len(doc.rows))

    drafts: list[tuple[str | None, str, IssueDraft]] = []
    results = [resolve_identity(d) for d in docs]
    identities, link_issues = link_modules([r.identity for r in results])
    dup_issues = check_duplicates(identities, {d.source_file: d.sha256 for d in docs})

    specs: list[ProductSpecification] = []
    for doc, res, ident in zip(docs, results, identities):
        pid = ident.product_id
        drafts += [(pid, doc.source_file, d) for d in doc.issues]
        drafts += [(pid, doc.source_file, d) for d in res.issues]
        drafts += [(pid, doc.source_file, d) for d in link_issues.get(pid, [])]
        drafts += [(pid, doc.source_file, d) for d in dup_issues.get(pid, [])]
        if doc.failed:
            continue
        assembly = assemble_product(doc, ident)
        specs += assembly.specs
        drafts += [(pid, doc.source_file, d) for d in assembly.issues
                   if d.code not in VALIDATOR_OWNED_CODES]

    issues = _to_issues(drafts)
    issues += validate_catalog(ValidationInput(
        identities=identities, specs=specs,
        page_counts={d.source_file: d.page_count for d in docs},
        page_texts={d.source_file: d.page_texts for d in docs if not d.failed},
        summaries={d.source_file: d.summary_text for d in docs},
        failed_files=frozenset(d.source_file for d in docs if d.failed),
    ))
    issues.sort(key=lambda i: (SEVERITY_ORDER[i.severity], i.product_id or "", i.code, i.issue_id))

    per_file: dict[str, Counter[str]] = defaultdict(Counter)
    open_by_pid: Counter[str] = Counter()
    for i in issues:
        if i.source_file:
            per_file[i.source_file][i.severity.value] += 1
        if i.product_id and i.severity is not Severity.INFO:
            open_by_pid[i.product_id] += 1
    specs_by_pid = Counter(s.product_id for s in specs)

    sources = [_source_row(d, i.product_id, specs_by_pid[i.product_id], per_file[d.source_file])
               for d, i in zip(docs, identities)]
    doc_info = {i.product_id: DocInfo(d.source_file, d.page_count, d.summary_text, d.summary_page)
                for d, i in zip(docs, identities)}
    products = build_products(identities, specs, doc_info, dict(open_by_pid))

    cat = Catalog(sources=sources, identities=identities, specs=specs, products=products,
                  issues=issues, docs=doc_info)
    log.info("catalog: %d products, %d specs, issues %s", len(products), len(specs),
             cat.severity_counts())
    return cat
