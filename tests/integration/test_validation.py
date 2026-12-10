"""Validator on the real catalog: 20 datasheets, 480 assembled specifications."""

from __future__ import annotations

from collections import Counter
from functools import lru_cache
from pathlib import Path

import pdfplumber
import pytest

from rapidflare_fde.ingestion.normalizer import clean
from rapidflare_fde.ingestion.pdf_reader import read_pdf
from rapidflare_fde.ingestion.product_parser import link_modules, resolve_identity
from rapidflare_fde.ingestion.spec_assembler import assemble_product
from rapidflare_fde.ingestion.validator import ValidationInput, severity_counts, validate_catalog


@lru_cache(maxsize=None)
def _inputs(dir_: str) -> ValidationInput:
    docs = [read_pdf(p) for p in sorted(Path(dir_).glob("*.pdf"))]
    ids, _ = link_modules([resolve_identity(d).identity for d in docs])
    specs = [s for d, i in zip(docs, ids) for s in assemble_product(d, i).specs]
    texts = {}
    for d in docs:
        with pdfplumber.open(d.path) as pdf:
            texts[d.source_file] = {p.page_number: clean(p.extract_text() or "") for p in pdf.pages}
    return ValidationInput(
        identities=ids, specs=specs, page_counts={d.source_file: d.page_count for d in docs},
        page_texts=texts, summaries={d.source_file: d.summary_text for d in docs},
    )


@pytest.fixture(scope="module")
def inp(datasheets_dir):
    return _inputs(str(datasheets_dir))


@pytest.fixture(scope="module")
def issues(inp):
    return validate_catalog(inp)


def test_inputs_are_the_full_catalog(inp):
    assert len(inp.identities) == 20 and len(inp.specs) == 480


def test_no_errors_one_warning(issues):
    assert severity_counts(issues) == {"error": 0, "warning": 1, "info": 13}


def test_issue_breakdown(issues):
    assert Counter((i.severity.value, i.code) for i in issues) == {
        ("warning", "MISSING_CORE_ATTRIBUTE"): 1,   # AI Blox prints no memory
        ("info", "PERF_BASIS_NOT_STATED"): 12,      # 20 TOPS rows, 8 with a stated precision
        ("info", "FAMILY_CANDIDATE_DIFFERS"): 1,    # Vecow 8 GB vs Xavier NX 16GB candidate
    }


def test_ai_blox_missing_memory_is_warning_not_error(issues):
    (w,) = [i for i in issues if i.severity.value == "warning"]
    assert (w.product_id, w.attribute_key) == ("ai-blox-blox-mx1010-1", "memory_capacity")
    assert "not zero" in w.message and w.suggested_action


def test_vecow_candidate_not_treated_as_its_module(issues):
    (i,) = [i for i in issues if i.code == "FAMILY_CANDIDATE_DIFFERS"]
    assert i.product_id == "vecow-eac-2100" and i.details["candidate"] == "nvidia-jetson-xavier-nx-16gb"


def test_perf_basis_infos_only_where_precision_unstated(issues, inp):
    flagged = {(i.product_id, i.message.split("-mode")[0]) for i in issues
               if i.code == "PERF_BASIS_NOT_STATED"}
    stated = {(s.product_id, s.mode.value) for s in inp.specs
              if s.attribute_key == "ai_perf_tops" and "precision" in s.qualifiers}
    assert not flagged & stated
    assert len(flagged) + len(stated) == 20


def test_every_spec_passes_provenance_checks(issues):
    """No VALUE_NOT_ON_PAGE / page / file errors: all 466 table values found on their page and
    all 14 summary values found in their summary."""
    assert not [i for i in issues if i.code in
                {"VALUE_NOT_ON_PAGE", "PAGE_OUT_OF_RANGE", "PROVENANCE_FILE_MISMATCH",
                 "MISSING_PROVENANCE", "ORPHAN_SPECIFICATION"}]


def test_expected_missing_values_not_reported(issues):
    """Thor-class modules print no Tensor Cores row: not an issue, and never zero."""
    assert not [i for i in issues if i.attribute_key in {"gpu_tensor_cores", "nvdla_engines"}]


def test_relationships_and_references_valid(issues):
    assert not [i for i in issues if i.code in
                {"INVALID_PRODUCT_REFERENCE", "INVALID_MODULE_RELATIONSHIP",
                 "MODULE_FAMILY_MISMATCH", "LINKED_MODULE_MEMORY_MISMATCH"}]


def test_validator_read_only_and_deterministic(inp):
    before = [s.model_dump() for s in inp.specs], [i.model_dump() for i in inp.identities]
    a, b = validate_catalog(inp), validate_catalog(inp)
    assert a == b
    assert ([s.model_dump() for s in inp.specs], [i.model_dump() for i in inp.identities]) == before


def test_issue_ids_unique(issues):
    assert len({i.issue_id for i in issues}) == len(issues)
