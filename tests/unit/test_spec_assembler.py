from pathlib import Path

from rapidflare_fde.catalog.schema import Mode, ProductIdentity, SourceRegion
from rapidflare_fde.ingestion.pdf_reader import RawDocument
from rapidflare_fde.ingestion.spec_assembler import assemble_product
from rapidflare_fde.ingestion.table_extractor import RawRow


def doc(rows, summary=None):
    raw = []
    counters: dict[int, int] = {}
    for page, g, a, v in rows:
        counters[page] = counters.get(page, 0) + 1
        raw.append(RawRow(page, counters[page], g, a, v, (g, a, v)))
    return RawDocument(path=Path("X.pdf"), source_file="X.pdf", sha256="0" * 64, size_bytes=1,
                       page_count=2, title_text="X", title_page=1, summary_text=summary,
                       summary_page=1 if summary else None, rows=raw)


IDENT = ProductIdentity(product_id="x", source_file="X.pdf", product_name="X",
                        name_source=SourceRegion.TITLE, display_name="X")


def test_table_rows_become_specs_with_provenance_in_order():
    a = assemble_product(doc([(1, "Memory", "Memory", "8 GB"), (1, "Compute", "CPU Cores", "6"),
                              (2, "Identity", "Lifecycle Status", "EOL")]), IDENT)
    assert [s.attribute_key for s in a.specs] == ["memory_capacity", "cpu_cores", "lifecycle_status"]
    last = a.specs[-1]
    assert (last.product_id, last.provenance.source_file, last.provenance.page,
            last.provenance.table_row, last.provenance.region) == ("x", "X.pdf", 2, 1, SourceRegion.TABLE)
    assert a.summary_specs == [] and a.issues == []


def test_unmapped_and_failed_rows_kept():
    a = assemble_product(doc([(1, "I/O", "Thunderbolt Ports", "2"), (1, "Compute", "CPU Cores", "six")]), IDENT)
    assert [s.attribute_key for s in a.specs] == ["unmapped__thunderbolt_ports", "cpu_cores"]
    assert a.specs[1].warnings == ["VALUE_PARSE_FAILED"] and a.specs[1].value_raw == "six"
    assert {i.code for i in a.issues} == {"UNKNOWN_ATTRIBUTE", "VALUE_PARSE_FAILED"}


def test_table_basis_attached_to_matching_mode():
    a = assemble_product(doc([
        (1, "Performance", "Max AI Performance (TOPS)", "200 TOPS"),
        (1, "Performance", "AI Performance Basis", "INT8 TOPS (sparse, Base)"),
        (1, "Performance", "Max AI Performance, Super mode (TOPS)", "241 TOPS"),
    ]), IDENT)
    base, _, sup = a.specs
    assert base.qualifiers == {"precision": "INT8", "sparsity": "sparse", "basis_source": "table"}
    assert sup.qualifiers == {}                                  # basis said Base only
    assert base.value_num == 200


def test_basis_without_target_reported():
    a = assemble_product(doc([(1, "Performance", "AI Performance Basis", "INT8 TOPS (dense)")]), IDENT)
    assert [i.code for i in a.issues] == ["BASIS_TARGET_MISSING"]


def test_summary_facts_appended_after_table_rows():
    a = assemble_product(doc([(1, "Compute", "CPU Cores", "6")],
                             summary="Pascal SoM; 1.33 TFLOPS FP16, dual-Denver + 4-core Cortex-A57"), IDENT)
    assert [s.provenance.region for s in a.specs] == [SourceRegion.TABLE] + [SourceRegion.SUMMARY] * 2
    assert {s.attribute_key for s in a.summary_specs} == {"fp16_tflops", "cpu_type"}


def test_summary_never_overwrites_table():
    a = assemble_product(doc([(1, "Memory", "Memory", "16 GB")], summary="SoM, 8GB LPDDR5."), IDENT)
    table_mem = a.table_specs[0]
    assert table_mem.value_num == 16 and table_mem.value_raw == "16 GB"
    assert [i.code for i in a.issues] == ["SUMMARY_TABLE_CONFLICT"]
    (summary_mem,) = a.summary_specs
    assert summary_mem.value_num == 8 and summary_mem.mode is Mode.BASE


def test_empty_document():
    a = assemble_product(doc([]), IDENT)
    assert a.specs == [] and a.issues == [] and a.claims == []
