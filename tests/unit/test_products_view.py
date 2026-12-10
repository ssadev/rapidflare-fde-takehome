from rapidflare_fde.catalog.schema import (
    Category,
    ModuleRelationship,
    ProductIdentity,
    Provenance,
    SourceRegion,
)
from rapidflare_fde.ingestion.attribute_registry import REGISTRY
from rapidflare_fde.ingestion.normalizer import normalize_row
from rapidflare_fde.ingestion.products_view import (
    IDENTITY_COLUMNS,
    PRODUCT_COLUMNS,
    DocInfo,
    build_product,
    registry_column_map,
)

SRC = "X_datasheet.pdf"


def ident(**kw):
    base = dict(product_id="x", source_file=SRC, product_name="Box", name_source=SourceRegion.TITLE,
                display_name="Acme Box", manufacturer="Acme", manufacturer_source=SourceRegion.TABLE,
                category=Category.EDGE_SYSTEM, category_source=SourceRegion.DERIVED,
                compute_module_family="Jetson Nano",
                module_relationship=ModuleRelationship.FAMILY_ONLY)
    return ProductIdentity(**(base | kw))


def spec(label, value, row=1, region=SourceRegion.TABLE, page=1):
    prov = Provenance(source_file=SRC, page=page, region=region,
                      table_row=row if region is SourceRegion.TABLE else None,
                      method="pdfplumber.table" if region is SourceRegion.TABLE else "regex:S05")
    return normalize_row(product_id="x", spec_group="G", attribute_raw=label, value_raw=value,
                         provenance=prov).spec


DOC = DocInfo(SRC, 2, "Acme box summary.", 1)


def build(specs, identity=None, issues=0):
    return build_product(identity or ident(), specs, DOC, issues)


# ----------------------------------------------------------- column contract

def test_columns_unique_and_cover_registry():
    assert len(PRODUCT_COLUMNS) == len(set(PRODUCT_COLUMNS)) == 67
    registry_cols = set(registry_column_map())
    assert registry_cols <= set(PRODUCT_COLUMNS)
    assert set(PRODUCT_COLUMNS) <= registry_cols | IDENTITY_COLUMNS


def test_each_column_fed_by_one_key_and_mode():
    pairs = [(k, m, b) for k, m, b in registry_column_map().values()]
    assert len(pairs) == len(set(pairs))


# --------------------------------------------------------------- values

def test_missing_stays_none_and_zero_stays_zero():
    p = build([spec("Tensor Cores", "0", 1)])
    assert p.columns["tensor_cores"] == 0
    assert p.columns["nvdla_engines"] is None and p.columns["memory_gb"] is None
    assert all(p.columns[c] is None for c in ("has_hdmi",) if c in p.columns)


def test_super_not_filled_from_base():
    p = build([spec("Max AI Performance (TOPS)", "100 TOPS", 1),
               spec("Power Envelope", "10–25 W", 2)])
    assert p.columns["ai_tops"] == 100 and p.columns["ai_tops_super"] is None
    assert (p.columns["power_min_w"], p.columns["power_max_w"]) == (10, 25)
    assert p.columns["power_super_min_w"] is None and p.columns["power_super_max_w"] is None


def test_super_values_in_super_columns():
    p = build([spec("Max AI Performance, Super mode (TOPS)", "157 TOPS", 1),
               spec("Memory Bandwidth, Super mode (GB/s)", "102", 2)])
    assert p.columns["ai_tops_super"] == 157 and p.columns["ai_tops"] is None
    assert p.columns["memory_bw_super_gbps"] == 102 and p.columns["memory_bw_gbps"] is None


def test_fp4_fp32_tops_separate():
    p = build([spec("Max AI Performance (TOPS)", "1,035 TOPS", 1),
               spec("Max FP4 AI Performance (TFLOPS)", "2,070 TFLOPS", 2),
               spec("Max FP32 TFLOPS", "8.064 TFLOPS", 3)])
    assert (p.columns["ai_tops"], p.columns["fp4_tflops"], p.columns["fp32_tflops"]) == (1035, 2070, 8.064)
    assert p.columns["ai_tops_basis"] is None                     # not stated -> not inferred


def test_int_types_preserved():
    p = build([spec("GPU CUDA Cores", "1,792", 1), spec("Power Input", "12–24 V", 2)])
    assert isinstance(p.columns["cuda_cores"], int)
    assert isinstance(p.columns["input_v_min"], int) and p.columns["input_v_max"] == 24


def test_lists_and_raw_text_columns():
    p = build([spec("Certifications", "CE, FCC Class A, UKCA", 1),
               spec("Dimensions", "128 × 96.75 × 27.44 mm", 2)])
    assert p.columns["certifications"] == "CE; FCC Class A; UKCA"
    assert p.columns["dimensions_mm"] == "128 × 96.75 × 27.44 mm"


def test_module_vs_system_temperatures_separate():
    p = build([spec("Module Max Junction Temperature", "105 °C", 1)])
    assert p.columns["module_tj_max_c"] == 105
    assert p.columns["op_temp_max_c"] is None


def test_table_wins_over_summary():
    s_sum = spec("Memory", "8 GB", region=SourceRegion.SUMMARY)
    p = build([s_sum, spec("Memory", "16 GB", 3)])
    assert p.columns["memory_gb"] == 16
    assert p.column_provenance["memory_gb"].region is SourceRegion.TABLE


def test_summary_only_value_used_with_summary_citation():
    p = build([spec("Memory", "8 GB", region=SourceRegion.SUMMARY)])
    assert p.columns["memory_gb"] == 8 and p.comment("memory_gb") == f"{SRC} p.1 (summary)"


def test_conflict_and_failed_rows_never_feed_columns():
    conflict = spec("Memory", "8 GB", region=SourceRegion.SUMMARY)
    conflict.warnings = ["SUMMARY_TABLE_CONFLICT"]
    failed = spec("USB Ports", "four", 2)
    p = build([conflict, failed])
    assert p.columns["memory_gb"] is None and p.columns["usb_ports"] is None


def test_unmapped_attribute_has_no_column():
    p = build([spec("Thunderbolt Ports", "2", 1)])
    assert not any(v == "2" for v in p.columns.values())


# --------------------------------------------------------------- perf basis

def tops(label, value, row, q):
    s = spec(label, value, row)
    s.qualifiers = q
    return s


def test_basis_base_only():
    p = build([tops("Max AI Performance (TOPS)", "200 TOPS", 1,
                    {"precision": "INT8", "sparsity": "sparse", "basis_source": "table"})])
    assert p.columns["ai_tops_basis"] == "INT8 sparse"
    assert "base basis from table" in p.comment("ai_tops_basis")


def test_basis_super_only_is_labelled():
    p = build([tops("Max AI Performance (TOPS)", "40 TOPS", 1, {}),
               tops("Max AI Performance, Super mode (TOPS)", "67 TOPS", 2,
                    {"precision": "INT8", "basis_source": "summary"})])
    assert p.columns["ai_tops_basis"] == "super: INT8"


# --------------------------------------------------------------- identity + comments

def test_identity_columns_and_notes():
    i = ident(module_family_candidates=["nvidia-jetson-nano"],
              field_provenance={"manufacturer": Provenance(source_file=SRC, page=1, region=SourceRegion.TABLE,
                                                           table_row=20, method="pdfplumber.table")})
    p = build([], identity=i, issues=2)
    assert (p.columns["product_id"], p.columns["display_name"], p.columns["category"]) == \
           ("x", "Acme Box", "Edge AI System")
    assert p.columns["module_relationship"] == "family_only"
    assert p.columns["module_family_candidates"] == "nvidia-jetson-nano"
    assert p.columns["compute_module_product_id"] is None
    assert p.comment("manufacturer") == f"{SRC} p.1 (table row 20)"
    assert "derived by rule" in p.comment("category")
    assert p.columns["issue_count"] == 2 and p.columns["pages"] == 2
    assert p.comment("summary") == f"{SRC} p.1 (summary)"


def test_every_populated_cell_has_a_comment():
    p = build([spec("Memory", "8 GB", 1), spec("Power Envelope", "7–15 W", 2)])
    for col, value in p.columns.items():
        assert (value is None) == (p.comment(col) is None), col


def test_failed_doc_without_manufacturer_or_category():
    i = ident(manufacturer=None, manufacturer_source=None, category=None, category_source=None,
              compute_module_family=None, module_relationship=ModuleRelationship.NOT_STATED)
    p = build_product(i, [], DocInfo(SRC, None, None, None), 1)
    assert p.columns["manufacturer"] is None and p.columns["category"] is None
    assert p.columns["product_id"] == "x" and p.columns["pages"] is None


def test_registry_descriptions_exist_for_all_columns():
    for col, (key, _, _) in registry_column_map().items():
        assert REGISTRY[key].description
