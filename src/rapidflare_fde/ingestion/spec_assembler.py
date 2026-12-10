"""Specification assembly: table rows + summary rules -> ProductSpecification list.

For one datasheet:

1. Normalise every table row (unknown labels and parse failures are kept).
2. Attach the printed AI Performance Basis (precision/sparsity) to the TOPS row
   in the mode it names, as qualifiers only (``basis_source=table``).
3. Run summary rules S01–S11: summary-only facts become summary rows, and claims are
   checked against the table (table values are never modified).

Output order is deterministic: table rows in page/row order, then summary rows.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from rapidflare_fde.catalog.schema import (
    Mode,
    ProductIdentity,
    ProductSpecification,
    Provenance,
    Severity,
    SourceRegion,
)
from rapidflare_fde.ingestion.issues import IssueDraft
from rapidflare_fde.ingestion.normalizer import normalize_row
from rapidflare_fde.ingestion.pdf_reader import RawDocument
from rapidflare_fde.ingestion.summary_extractor import Claim, extract_summary, resolve_claims

BASIS_TARGET_MISSING = "BASIS_TARGET_MISSING"
TABLE_METHOD = "pdfplumber.table"


@dataclass
class Assembly:
    product_id: str
    specs: list[ProductSpecification] = field(default_factory=list)
    issues: list[IssueDraft] = field(default_factory=list)
    claims: list[Claim] = field(default_factory=list)

    @property
    def table_specs(self) -> list[ProductSpecification]:
        return [s for s in self.specs if s.provenance.region is SourceRegion.TABLE]

    @property
    def summary_specs(self) -> list[ProductSpecification]:
        return [s for s in self.specs if s.provenance.region is SourceRegion.SUMMARY]


def _apply_table_basis(specs: list[ProductSpecification]) -> list[IssueDraft]:
    issues: list[IssueDraft] = []
    for basis in (s for s in specs if s.attribute_key == "ai_perf_basis"):
        q = {k: v for k, v in basis.qualifiers.items() if k in ("precision", "sparsity")}
        if not q:
            continue
        mode = Mode.SUPER if basis.qualifiers.get("basis_mode") == "Super" else Mode.BASE
        target = next((s for s in specs if s.attribute_key == "ai_perf_tops" and s.mode is mode
                       and s.provenance.region is SourceRegion.TABLE), None)
        if target is None:
            issues.append(IssueDraft(
                BASIS_TARGET_MISSING,
                f"AI Performance Basis printed but no {mode.value}-mode TOPS row to attach it to",
                severity=Severity.INFO, attribute_key="ai_perf_basis",
                page=basis.provenance.page, details={"basis": basis.value_raw}))
            continue
        target.qualifiers = dict(target.qualifiers) | q | {"basis_source": "table"}
    return issues


def assemble_product(doc: RawDocument, identity: ProductIdentity) -> Assembly:
    pid = identity.product_id
    out = Assembly(product_id=pid)

    for r in doc.rows:
        prov = Provenance(source_file=doc.source_file, page=r.page, region=SourceRegion.TABLE,
                          table_row=r.table_row, method=TABLE_METHOD)
        res = normalize_row(product_id=pid, spec_group=r.spec_group, attribute_raw=r.attribute,
                            value_raw=r.value, provenance=prov)
        out.specs.append(res.spec)
        out.issues += res.issues

    out.issues += _apply_table_basis(out.specs)

    summary = extract_summary(doc.summary_text, product_id=pid, source_file=doc.source_file,
                              page=doc.summary_page)
    out.claims = summary.claims
    out.issues += summary.issues
    claim_rows, claim_issues = resolve_claims(
        summary.claims, out.specs, product_id=pid, source_file=doc.source_file,
        page=doc.summary_page or 1,
    )
    out.issues += claim_issues

    # Summary facts and claim rows: one row per (key, mode); first rule wins.
    seen = {(s.attribute_key, s.mode) for s in out.specs
            if s.provenance.region is SourceRegion.SUMMARY}
    for s in summary.facts + claim_rows:
        if (s.attribute_key, s.mode) not in seen:
            out.specs.append(s)
            seen.add((s.attribute_key, s.mode))
    return out
