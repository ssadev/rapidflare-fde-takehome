"""Summary rules + specification assembly on the 20 real datasheets."""

from __future__ import annotations

from collections import Counter
from functools import lru_cache
from pathlib import Path

import pytest

from rapidflare_fde.catalog.schema import Mode, SourceRegion
from rapidflare_fde.ingestion.normalizer import clean
from rapidflare_fde.ingestion.pdf_reader import read_pdf
from rapidflare_fde.ingestion.product_parser import link_modules, resolve_identity
from rapidflare_fde.ingestion.spec_assembler import assemble_product
from rapidflare_fde.ingestion.summary_extractor import ClaimStatus

# product_id -> {attribute_key: expected summary-derived value}
EXPECTED_SUMMARY_FACTS = {
    "nvidia-igx-orin-700": {"lifecycle_until": 2033},
    "nvidia-igx-t5000": {"part_numbers_mentioned": ["900-23834-0080-000", "900-13834-0080-001"],
                         "cpu_type": "14-core Neoverse-V3AE"},
    "nvidia-jetson-agx-orin-32gb": {"cpu_type": "8-core Cortex-A78AE"},
    "nvidia-jetson-agx-orin-64gb": {"cpu_type": "12-core Cortex-A78AE"},
    "nvidia-jetson-agx-xavier-32gb": {"cpu_type": "8-core Carmel"},
    "nvidia-jetson-nano": {"fp16_tflops": 0.472, "cpu_type": "4-core Cortex-A57"},
    "nvidia-jetson-orin-nx-16gb": {"cpu_type": "8-core Cortex-A78AE"},
    "nvidia-jetson-orin-nano-8gb": {"cpu_type": "6-core Cortex-A78AE"},
    "nvidia-jetson-orin-nano-super-developer-kit": {"list_price_usd": 249},
    "nvidia-jetson-tx2": {"fp16_tflops": 1.33, "cpu_type": "dual-Denver + 4-core Cortex-A57"},
    "nvidia-jetson-xavier-nx-16gb": {"cpu_type": "6-core Carmel"},
}


@lru_cache(maxsize=None)
def _assemble(dir_: str):
    docs = [read_pdf(p) for p in sorted(Path(dir_).glob("*.pdf"))]
    ids, _ = link_modules([resolve_identity(d).identity for d in docs])
    return {i.product_id: (d, assemble_product(d, i)) for d, i in zip(docs, ids)}


@pytest.fixture(scope="module")
def assembled(datasheets_dir):
    return _assemble(str(datasheets_dir))


def all_specs(assembled):
    return [s for _, a in assembled.values() for s in a.specs]


def test_totals(assembled):
    specs = all_specs(assembled)
    regions = Counter(s.provenance.region for s in specs)
    assert regions == {SourceRegion.TABLE: 466, SourceRegion.SUMMARY: 14}
    assert len(specs) == 480


def test_table_specs_one_per_raw_row(assembled):
    for doc, a in assembled.values():
        assert [(s.provenance.page, s.provenance.table_row) for s in a.table_specs] == \
               [(r.page, r.table_row) for r in doc.rows]
        assert [s.value_raw for s in a.table_specs] == [r.value for r in doc.rows]
        assert [s.attribute_raw for s in a.table_specs] == [r.attribute for r in doc.rows]


def test_all_table_rows_mapped_and_parsed(assembled):
    for s in all_specs(assembled):
        assert not s.attribute_key.startswith("unmapped__") and not s.parse_failed, s
        assert s.warnings == [], s


@pytest.mark.parametrize("pid", sorted(EXPECTED_SUMMARY_FACTS))
def test_summary_facts_per_product(assembled, pid):
    _, a = assembled[pid]
    got = {}
    for s in a.summary_specs:
        got[s.attribute_key] = (s.value_list or s.value_text
                                if s.value_num is None else pytest.approx(s.value_num))
    assert got == EXPECTED_SUMMARY_FACTS[pid]


def test_products_without_summary_facts(assembled):
    none = sorted(pid for pid, (_, a) in assembled.items() if not a.summary_specs)
    assert none == sorted(set(assembled) - set(EXPECTED_SUMMARY_FACTS))
    assert len(none) == 9


def test_summary_provenance_and_raw_text(assembled):
    for doc, a in assembled.values():
        for s in a.summary_specs:
            p = s.provenance
            assert (p.source_file, p.page, p.region, p.table_row) == \
                   (doc.source_file, doc.summary_page, SourceRegion.SUMMARY, None)
            assert p.method.startswith("regex:S")
            # value_raw is verbatim summary text (S02 joins its matches with "; ")
            for part in s.value_raw.split("; "):
                assert part in doc.summary_text, (s.attribute_key, part)


def test_fp16_conversion(assembled):
    nano = next(s for s in assembled["nvidia-jetson-nano"][1].summary_specs
                if s.attribute_key == "fp16_tflops")
    assert (nano.value_raw, nano.unit, nano.qualifiers["converted_from"]) == \
           ("472 GFLOPS FP16", "TFLOPS", "GFLOPS")


def test_all_claims_match_table_no_conflicts(assembled):
    claims = [c for _, a in assembled.values() for c in a.claims]
    assert len(claims) == 58
    assert {c.status for c in claims} == {ClaimStatus.MATCHED}
    issues = Counter(i.code for _, a in assembled.values() for i in a.issues)
    assert issues == {"PRICE_FROM_SUMMARY": 1}


def test_orin_nano_8gb_super_mode_claims(assembled):
    _, a = assembled["nvidia-jetson-orin-nano-8gb"]
    by = {(c.rule, c.targets[0].key): c.matched_mode for c in a.claims}
    assert by[("S06", "memory_bandwidth")] is Mode.SUPER          # "102 GB/s"
    assert by[("S05", "power_envelope")] is Mode.SUPER            # "7–25W"
    assert by[("S03", "ai_perf_tops")] is Mode.SUPER              # "67 INT8 TOPS (Super mode)"
    assert by[("S06", "memory_capacity")] is Mode.BASE


def test_table_values_untouched_by_summary(assembled):
    _, a = assembled["nvidia-jetson-orin-nano-8gb"]
    bw = {s.mode: s.value_num for s in a.table_specs if s.attribute_key == "memory_bandwidth"}
    assert bw == {Mode.BASE: 68, Mode.SUPER: 102}


@pytest.mark.parametrize(
    "pid,mode,qualifiers",
    [
        ("nvidia-jetson-agx-orin-32gb", Mode.BASE,
         {"precision": "INT8", "sparsity": "sparse", "basis_source": "table"}),
        ("neousys-nru-120s", Mode.BASE,
         {"precision": "INT8", "sparsity": "dense", "basis_source": "table"}),
        ("nvidia-jetson-agx-orin-64gb", Mode.BASE,
         {"precision": "INT8", "sparsity": "sparse", "basis_source": "summary"}),
        ("nvidia-jetson-orin-nx-16gb", Mode.SUPER, {"precision": "INT8", "basis_source": "summary"}),
        ("nvidia-jetson-agx-thor-t5000", Mode.BASE, {}),          # basis not stated: not guessed
        ("aetina-aib-mn33-s1", Mode.SUPER, {}),                   # "117 TOPS" has no precision
    ],
)
def test_tops_basis_qualifiers(assembled, pid, mode, qualifiers):
    _, a = assembled[pid]
    (tops,) = [s for s in a.table_specs if s.attribute_key == "ai_perf_tops" and s.mode is mode]
    assert tops.qualifiers == qualifiers


def test_assembly_deterministic(datasheets_dir):
    a = _assemble.__wrapped__(str(datasheets_dir))
    b = _assemble.__wrapped__(str(datasheets_dir))
    dump = lambda r: [s.model_dump() for _, x in sorted(r.items()) for s in x[1].specs]  # noqa: E731
    assert dump(a) == dump(b)
