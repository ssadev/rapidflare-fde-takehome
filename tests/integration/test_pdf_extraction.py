"""Extraction checks against the 20 real datasheets.

Expected structure (title, rows per page) was established in Phase 2 with
pdftotext, independently of pdfplumber, so these tests cross-check the extractor.
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path

import pdfplumber
import pytest

from rapidflare_fde.ingestion.normalizer import clean
from rapidflare_fde.ingestion.pdf_reader import RawDocument, read_pdf

# file stem -> (title, data rows per page)
EXPECTED = {
    "AI_Blox_Blox_MX1010_1": ("Blox - MX1010-1", [33, 1]),
    "Aetina_AIB_MN33_S1": ("AIB-MN33-S1", [31, 15]),
    "NVIDIA_IGX_Orin_700": ("IGX Orin 700", [10]),
    "NVIDIA_IGX_T5000": ("IGX T5000", [12]),
    "NVIDIA_IGX_Thor_Developer_Kit_Mini": ("IGX Thor Developer Kit Mini", [15]),
    "NVIDIA_Jetson_AGX_Orin_32GB": ("Jetson AGX Orin 32GB", [19]),
    "NVIDIA_Jetson_AGX_Orin_64GB": ("Jetson AGX Orin 64GB", [16]),
    "NVIDIA_Jetson_AGX_Orin_Industrial": ("Jetson AGX Orin Industrial", [16]),
    "NVIDIA_Jetson_AGX_Thor_T5000": ("Jetson AGX Thor T5000", [15]),
    "NVIDIA_Jetson_AGX_Xavier_32GB": ("Jetson AGX Xavier 32GB", [16]),
    "NVIDIA_Jetson_Nano": ("Jetson Nano", [14]),
    "NVIDIA_Jetson_Orin_NX_16GB": ("Jetson Orin NX 16GB", [20]),
    "NVIDIA_Jetson_Orin_Nano_8GB": ("Jetson Orin Nano 8GB", [19]),
    "NVIDIA_Jetson_Orin_Nano_Super_Developer_Kit": ("Jetson Orin Nano Super Developer Kit", [21]),
    "NVIDIA_Jetson_T4000": ("Jetson T4000", [15]),
    "NVIDIA_Jetson_TX2": ("Jetson TX2", [16]),
    "NVIDIA_Jetson_Xavier_NX_16GB": ("Jetson Xavier NX 16GB", [16]),
    "Neousys_NRU_120S": ("NRU-120S", [32, 20]),
    "Seeed_Studio_reComputer_Industrial_J2012": ("reComputer Industrial J2012", [32, 19]),
    "Vecow_EAC_2100": ("EAC-2100", [32, 11]),
}
TOTAL_ROWS = 466
STEMS = sorted(EXPECTED)


@lru_cache(maxsize=None)
def _read(path: str) -> RawDocument:
    return read_pdf(Path(path))


def doc_for(datasheets_dir: Path, stem: str) -> RawDocument:
    return _read(str(datasheets_dir / f"{stem}_datasheet.pdf"))


def all_docs(datasheets_dir: Path) -> list[RawDocument]:
    return [doc_for(datasheets_dir, s) for s in STEMS]


def row(doc: RawDocument, attribute: str):
    matches = [r for r in doc.rows if r.attribute == attribute]
    assert len(matches) == 1, f"{attribute!r}: {len(matches)} matches"
    return matches[0]


# ----------------------------------------------------------------- inventory

def test_exactly_the_expected_20_pdfs(datasheets_dir):
    stems = sorted(p.stem.removesuffix("_datasheet") for p in datasheets_dir.glob("*.pdf"))
    assert stems == STEMS


@pytest.mark.parametrize("stem", STEMS)
def test_pdf_opens_with_metadata_and_structure(datasheets_dir, stem):
    doc = doc_for(datasheets_dir, stem)
    title, per_page = EXPECTED[stem]
    assert not doc.failed, doc.error
    assert doc.page_count == len(per_page)
    assert doc.tables_per_page == [1] * len(per_page)        # exactly one table per page
    assert doc.title_text == title and doc.title_page == 1
    assert doc.summary_text and doc.summary_page == 1
    assert doc.pdf_title.endswith(f" {title} datasheet (sample)")  # "<Manufacturer> <title> ..."
    assert doc.pdf_producer.startswith("ReportLab")
    rows_per_page = [sum(1 for r in doc.rows if r.page == p) for p in range(1, len(per_page) + 1)]
    assert rows_per_page == per_page
    assert doc.issues == [], [i.code for i in doc.issues]


def test_total_rows_is_466(datasheets_dir):
    assert sum(len(d.rows) for d in all_docs(datasheets_dir)) == TOTAL_ROWS


# ------------------------------------------------------------------ row quality

def test_no_empty_cells_and_no_headers(datasheets_dir):
    for d in all_docs(datasheets_dir):
        for r in d.rows:
            assert r.spec_group and r.attribute and r.value, (d.source_file, r)
            assert len(r.raw_cells) == 3
            assert (r.spec_group.casefold(), r.attribute.casefold()) != ("spec type", "attribute")


def test_row_numbering_is_contiguous_per_page(datasheets_dir):
    for d in all_docs(datasheets_dir):
        for p in range(1, d.page_count + 1):
            idx = [r.table_row for r in d.rows if r.page == p]
            assert idx == list(range(1, len(idx) + 1)), (d.source_file, p)


def test_every_value_appears_on_its_cited_page(datasheets_dir):
    """Provenance check: the cleaned value text is present in that page's text."""
    for d in all_docs(datasheets_dir):
        with pdfplumber.open(d.path) as pdf:
            page_text = {p.page_number: clean(p.extract_text() or "") for p in pdf.pages}
        for r in d.rows:
            assert r.value in page_text[r.page], (d.source_file, r.page, r.value)


# --------------------------------------------------- page numbers on 2-page docs

@pytest.mark.parametrize(
    "stem,attribute,page,value",
    [
        ("AI_Blox_Blox_MX1010_1", "Compute Module Families", 2, "Jetson Nano"),
        ("AI_Blox_Blox_MX1010_1", "Compute Platforms", 1, "NVIDIA Jetson"),
        ("Aetina_AIB_MN33_S1", "Max AI Performance, Super mode (TOPS)", 2, "117 TOPS"),
        ("Aetina_AIB_MN33_S1", "Partner Programs", 1, "NVIDIA Jetson Partner Network"),
        ("Neousys_NRU_120S", "Lifecycle Status", 2, "EOL"),
        ("Neousys_NRU_120S", "Manufacturer", 1, "Neousys"),
        ("Seeed_Studio_reComputer_Industrial_J2012", "Product Line", 1,
         "Seeed reComputer Industrial"),
        ("Seeed_Studio_reComputer_Industrial_J2012", "Lifecycle Status", 2, "EOL"),
        ("Vecow_EAC_2100", "Weight", 1, "1,300 g"),
        ("Vecow_EAC_2100", "Application Domains", 2, "railway"),
    ],
)
def test_page_provenance(datasheets_dir, stem, attribute, page, value):
    r = row(doc_for(datasheets_dir, stem), attribute)
    assert (r.page, r.value) == (page, value)


def test_page2_numbering_restarts(datasheets_dir):
    r = row(doc_for(datasheets_dir, "Aetina_AIB_MN33_S1"), "Certifications")
    assert (r.page, r.table_row) == (2, 1)


# ------------------------------------------------------------------ wrapped text

@pytest.mark.parametrize(
    "stem,attribute,value,raw_has_newline_in",
    [
        ("Aetina_AIB_MN33_S1", "Vibration Rating",
         "1 Grms, IEC 60068-2-64, random, 5 ~ 500 Hz, 1 hr/axis", 2),
        ("Aetina_AIB_MN33_S1", "Max AI Performance, Super mode (TOPS)", "117 TOPS", 1),
        ("NVIDIA_Jetson_Orin_NX_16GB", "Max AI Performance, Super mode (TOPS)", "157 TOPS", 1),
        ("Neousys_NRU_120S", "Operating Temp Condition",
         "Depends on power mode, Depends on installed peripherals", 2),
        ("Neousys_NRU_120S", "Certifications",
         "CE, FCC Class A, EN 55032, EN 55035, MIL-STD-810G", 2),
        ("Vecow_EAC_2100", "Vibration Rating",
         "MIL-STD-810G, Method 514.7, Procedure I, Category 4", 2),
    ],
)
def test_wrapped_cells(datasheets_dir, stem, attribute, value, raw_has_newline_in):
    r = row(doc_for(datasheets_dir, stem), attribute)
    assert r.value == value
    assert "\n" in r.raw_cells[raw_has_newline_in]            # raw text preserved as extracted
    assert "\n" not in r.attribute and "\n" not in r.value


# ------------------------------------------------------------- title and summary

def test_summary_text_spot_checks(datasheets_dir):
    nano = doc_for(datasheets_dir, "NVIDIA_Jetson_Nano").summary_text
    assert nano.startswith("Entry Maxwell SoM; 472 GFLOPS FP16")
    aetina = doc_for(datasheets_dir, "Aetina_AIB_MN33_S1").summary_text
    assert aetina.endswith("12-24 VDC, -25 to +80 °C.")
    igx = doc_for(datasheets_dir, "NVIDIA_IGX_Orin_700").summary_text
    assert "10-year lifecycle (until 2033)" in igx
    assert "Specifications" not in igx and "IGX Orin 700 IGX" not in igx


# ------------------------------------------------------------------ determinism

def test_checksums_deterministic_and_correct(datasheets_dir):
    for stem in STEMS:
        path = datasheets_dir / f"{stem}_datasheet.pdf"
        a, b = read_pdf(path), read_pdf(path)
        assert a.sha256 == b.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
        assert a.size_bytes == path.stat().st_size
        assert a.rows == b.rows and a.summary_text == b.summary_text


def test_checksums_unique(datasheets_dir):
    shas = [d.sha256 for d in all_docs(datasheets_dir)]
    assert len(set(shas)) == len(shas)
