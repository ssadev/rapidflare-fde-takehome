from datetime import datetime

from openpyxl import load_workbook

from rapidflare_fde.catalog.schema import (
    Category,
    ExtractionIssue,
    Mode,
    ModuleRelationship,
    ProductIdentity,
    Provenance,
    Severity,
    SourceDocument,
    SourceRegion,
    SourceStatus,
)
from rapidflare_fde.ingestion.excel_writer import (
    ATTRIBUTE_COLUMNS,
    ISSUE_COLUMNS,
    SHEETS,
    SOURCE_COLUMNS,
    SPEC_COLUMNS,
    cell_value,
    write_workbook,
)
from rapidflare_fde.ingestion.normalizer import normalize_row
from rapidflare_fde.ingestion.pipeline import Catalog
from rapidflare_fde.ingestion.products_view import PRODUCT_COLUMNS, DocInfo, build_products


def test_cell_value_conversions():
    assert cell_value(None) is None and cell_value("") is None
    assert cell_value(0) == 0 and cell_value(False) is False and cell_value(0.236) == 0.236
    assert cell_value(Mode.SUPER) == "super"
    assert cell_value(["CE", "FCC"]) == "CE; FCC" and cell_value([]) is None
    assert cell_value({"precision": "INT8", "sparsity": "sparse"}) == "precision=INT8; sparsity=sparse"
    assert cell_value({}) is None
    assert cell_value([100.0, 87.0]) == "100.0; 87.0"
    assert cell_value({Category.MODULE, Category.DEV_KIT}) == "Developer Kit; System-on-Module"


def tiny_catalog() -> Catalog:
    src = "A_Box_datasheet.pdf"
    ident = ProductIdentity(product_id="a-box", source_file=src, product_name="Box",
                            name_source=SourceRegion.TITLE, display_name="A Box", manufacturer="A",
                            manufacturer_source=SourceRegion.TABLE, category=Category.EDGE_SYSTEM,
                            category_source=SourceRegion.DERIVED, compute_module_family="Jetson Nano",
                            module_relationship=ModuleRelationship.FAMILY_ONLY)
    specs = []
    for i, (label, value) in enumerate([("Memory", "8 GB"), ("GPU CUDA Cores", "1,024"),
                                        ("Max FP32 TFLOPS", "0.236 TFLOPS"), ("PoE", "Yes"),
                                        ("Power Input", "12–24 V")], 1):
        prov = Provenance(source_file=src, page=1, region=SourceRegion.TABLE, table_row=i,
                          method="pdfplumber.table")
        specs.append(normalize_row(product_id="a-box", spec_group="G", attribute_raw=label,
                                   value_raw=value, provenance=prov).spec)
    docs = {"a-box": DocInfo(src, 1, "A summary.", 1)}
    issue = ExtractionIssue(issue_id="x:1", severity=Severity.WARNING, code="MISSING_CORE_ATTRIBUTE",
                            product_id="a-box", source_file=src, attribute_key="compute_platform",
                            message="m", suggested_action="ask", details={"k": "v"})
    source = SourceDocument(source_file=src, sha256="0" * 64, size_bytes=10, page_count=1,
                            product_id="a-box", status=SourceStatus.WARNING, issues_warning=1)
    return Catalog(sources=[source], identities=[ident], specs=specs,
                   products=build_products([ident], specs, docs, {"a-box": 1}),
                   issues=[issue], docs=docs)


def test_workbook_structure(tmp_path):
    path = write_workbook(tiny_catalog(), tmp_path / "out" / "cat.xlsx")
    wb = load_workbook(path)
    assert tuple(wb.sheetnames) == SHEETS
    for name, cols in [("Products", PRODUCT_COLUMNS), ("Specifications", SPEC_COLUMNS),
                       ("Attributes", ATTRIBUTE_COLUMNS), ("Sources", SOURCE_COLUMNS),
                       ("Issues", ISSUE_COLUMNS)]:
        ws = wb[name]
        assert [c.value for c in ws[1]] == cols
        assert ws.freeze_panes is not None and ws.auto_filter.ref.startswith("A1:")
        assert ws.cell(1, 1).font.bold
    assert wb.properties.creator == "rapidflare-fde"
    assert wb.properties.created == datetime(2026, 1, 1)


def test_values_types_blanks_and_comments(tmp_path):
    wb = load_workbook(write_workbook(tiny_catalog(), tmp_path / "c.xlsx"))
    ws = wb["Products"]
    row = {h.value: c for h, c in zip(ws[1], ws[2])}
    assert row["memory_gb"].value == 8 and row["memory_gb"].data_type == "n"
    assert row["cuda_cores"].value == 1024 and isinstance(row["cuda_cores"].value, int)
    assert row["fp32_tflops"].value == 0.236
    assert (row["input_v_min"].value, row["input_v_max"].value) == (12, 24)
    assert row["tensor_cores"].value is None and row["tensor_cores"].comment is None
    assert row["memory_gb"].comment.text == "Source: A_Box_datasheet.pdf p.1 (table row 1)"
    assert "derived by rule" in row["category"].comment.text
    assert ws.cell(1, PRODUCT_COLUMNS.index("memory_gb") + 1).comment.text.startswith("[Memory / storage]")

    spec = wb["Specifications"]
    rows = [{h.value: c.value for h, c in zip(spec[1], r)} for r in spec.iter_rows(min_row=2)]
    poe = next(r for r in rows if r["attribute_key"] == "has_poe")
    assert poe["value_bool"] is True and poe["value_num"] is None and poe["warnings"] is None
    cores = next(r for r in rows if r["attribute_key"] == "gpu_cuda_cores")
    assert (cores["value_raw"], cores["value_num"], cores["unit"]) == ("1,024", 1024, "cores")
    assert (cores["source_file"], cores["page"], cores["source_region"], cores["table_row"],
            cores["method"]) == ("A_Box_datasheet.pdf", 1, "table", 2, "pdfplumber.table")


def test_issues_and_sources_and_readme(tmp_path):
    wb = load_workbook(write_workbook(tiny_catalog(), tmp_path / "c.xlsx"))
    iss = wb["Issues"]
    r = {h.value: c for h, c in zip(iss[1], iss[2])}
    assert r["severity"].value == "warning" and r["severity"].fill.fgColor.rgb.endswith("FFE699")
    assert r["details"].value == "k=v" and r["suggested_action"].value == "ask"
    src = {h.value: c.value for h, c in zip(wb["Sources"][1], wb["Sources"][2])}
    assert src["status"] == "warning" and src["issues_warning"] == 1 and src["error"] is None
    readme = {r[0].value: r[1].value for r in wb["README"].iter_rows()}
    for sheet in SHEETS[:-1]:
        assert readme[sheet]
    assert readme["Products"] and "Not stated" in readme["Empty cell"]
    assert readme["Specifications"] and readme["Products"]


def test_attributes_sheet_lists_registry_and_coverage(tmp_path):
    wb = load_workbook(write_workbook(tiny_catalog(), tmp_path / "c.xlsx"))
    rows = {r[0].value: {h.value: c.value for h, c in zip(wb["Attributes"][1], r)}
            for r in wb["Attributes"].iter_rows(min_row=2)}
    assert rows["memory_capacity"]["coverage"] == 1 and rows["gpu_tensor_cores"]["coverage"] == 0
    assert rows["power_envelope"]["products_column"] == \
        "power_min_w; power_max_w; power_super_min_w; power_super_max_w"
    assert "[super]" in rows["ai_perf_tops"]["raw_labels"]
    assert rows["cpu_type"]["raw_labels"] == "(summary-derived)"
