import math

import pytest

from rapidflare_fde.catalog.schema import (
    Category,
    ModuleRelationship,
    ProductIdentity,
    Provenance,
    SourceRegion,
)
from rapidflare_fde.ingestion.normalizer import normalize_row
from rapidflare_fde.ingestion.validator import ValidationInput, severity_counts, validate_catalog


def ident(pid="sys", category=Category.EDGE_SYSTEM, **kw):
    base = dict(product_id=pid, source_file=f"{pid}.pdf", product_name=pid.upper(),
                name_source=SourceRegion.TITLE, display_name=pid.upper(), category=category,
                category_source=SourceRegion.TABLE, compute_module_family="Jetson Nano",
                module_relationship=(ModuleRelationship.IS_MODULE if category is Category.MODULE
                                     else ModuleRelationship.FAMILY_ONLY))
    return ProductIdentity(**(base | kw))


def spec(label, value, pid="sys", page=1, row=1, region=SourceRegion.TABLE, source=None):
    prov = Provenance(source_file=source or f"{pid}.pdf", page=page, region=region,
                      table_row=row if region is SourceRegion.TABLE else None,
                      method="pdfplumber.table" if region is SourceRegion.TABLE else "regex:S07")
    return normalize_row(product_id=pid, spec_group="G", attribute_raw=label, value_raw=value,
                         provenance=prov).spec


# Every core attribute for an Edge AI System, so tests only see the issue they target.
SYS_CORE = [("Compute Platforms", "NVIDIA Jetson"), ("Compute Module Families", "Jetson Nano"),
            ("Memory", "8 GB")]
MOD_CORE = SYS_CORE + [("CPU Cores", "4"), ("GPU CUDA Cores", "128"), ("GPU Architecture", "Maxwell")]


def core_specs(pid="sys", rows=SYS_CORE, start=100):
    return [spec(l, v, pid, row=start + i) for i, (l, v) in enumerate(rows)]


def run(identities, specs, page_counts=None, **kw):
    pcs = page_counts or {i.source_file: 2 for i in identities}
    return validate_catalog(ValidationInput(identities=identities, specs=specs, page_counts=pcs, **kw))


def codes(issues, severity=None):
    return sorted(i.code for i in issues if severity is None or i.severity.value == severity)


# ---------------------------------------------------------------- clean baseline

def test_clean_product_has_no_issues():
    assert run([ident()], core_specs()) == []


def test_issue_record_shape():
    (issue,) = run([ident()], core_specs() + [spec("Weight", "999999 g", row=1)])
    assert issue.code == "VALUE_OUT_OF_BOUNDS" and issue.severity.value == "warning"
    assert (issue.product_id, issue.attribute_key, issue.source_file, issue.page) == \
           ("sys", "weight", "sys.pdf", 1)
    assert issue.suggested_action and issue.message and issue.issue_id.startswith("V:sys:")


# ------------------------------------------------------------- numeric checks (1)

@pytest.mark.parametrize(
    "label,value",
    [("Memory Bandwidth (GB/s)", "20480"),            # decimal point lost
     ("Min Operating Temp (device)", "-250 °C"),
     ("Power Envelope", "15–4000 W"),
     ("USB Ports", "400"),
     ("Dimensions", "0.1 × 41 × 227.2 mm")],
)
def test_out_of_bounds(label, value):
    assert "VALUE_OUT_OF_BOUNDS" in codes(run([ident()], core_specs() + [spec(label, value)]))


def test_non_finite_number_is_error():
    s = spec("Weight", "700 g")
    s.value_num = math.inf
    assert "INVALID_NUMBER" in codes(run([ident()], core_specs() + [s]), "error")


def test_bounds_skipped_when_unit_mismatch_already_flagged():
    s = spec("Memory", "8192 MB")              # flagged UNIT_MISMATCH by the normaliser
    issues = run([ident()], [x for x in core_specs() if x.attribute_key != "memory_capacity"] + [s])
    assert "VALUE_OUT_OF_BOUNDS" not in codes(issues)


# -------------------------------------------------------------- ranges (2)

def test_operating_temp_min_not_below_max():
    s = core_specs() + [spec("Min Operating Temp (device)", "60 °C", row=1),
                        spec("Max Operating Temp (device)", "-20 °C", row=2)]
    assert "RANGE_INVERTED" in codes(run([ident()], s))


def test_super_below_base():
    s = core_specs() + [spec("Max AI Performance (TOPS)", "100 TOPS", row=1),
                        spec("Max AI Performance, Super mode (TOPS)", "67 TOPS", row=2)]
    assert "SUPER_BELOW_BASE" in codes(run([ident()], s))


def test_super_power_range_below_base():
    s = core_specs() + [spec("Power Envelope", "7–25 W", row=1),
                        spec("Power Envelope, Super mode", "7–15 W", row=2)]
    assert "SUPER_BELOW_BASE" in codes(run([ident()], s))


@pytest.mark.parametrize(
    "rows",
    [[("PoE Port Count", "4"), ("Ethernet Ports", "2")],
     [("Digital I/O Channels (Total)", "8"), ("Digital Input Channels", "3"),
      ("Digital Output Channels", "4")],
     [("M.2 Slot Count", "2"), ("M.2 Slots (Key / Size)", "B-key 3052, E-key 2230, M-key 2280")]],
)
def test_io_count_inconsistencies(rows):
    s = core_specs() + [spec(l, v, row=i) for i, (l, v) in enumerate(rows, 1)]
    assert "IO_COUNT_INCONSISTENT" in codes(run([ident()], s))


def test_consistent_io_counts_pass():
    rows = [("PoE Port Count", "4"), ("Ethernet Ports", "4"), ("Digital I/O Channels (Total)", "7"),
            ("Digital Input Channels", "3"), ("Digital Output Channels", "4"),
            ("M.2 Slot Count", "1"), ("M.2 Slots (Key / Size)", "M-key 2280")]
    assert run([ident()], core_specs() + [spec(l, v, row=i) for i, (l, v) in enumerate(rows, 1)]) == []


# ------------------------------------------------------------- duplicates (3)

def test_duplicate_attribute_with_different_values_warns():
    s = core_specs() + [spec("USB Ports", "4", row=1), spec("USB Ports", "6", page=2, row=1)]
    (d,) = [i for i in run([ident()], s) if i.code == "DUPLICATE_ATTRIBUTE"]
    assert d.severity.value == "warning" and d.details["pages"] == "p1r1, p2r1"


def test_duplicate_attribute_same_value_is_info():
    s = core_specs() + [spec("USB Ports", "4", row=1), spec("USB Ports", "4", row=2)]
    (d,) = [i for i in run([ident()], s) if i.code == "DUPLICATE_ATTRIBUTE"]
    assert d.severity.value == "info"


def test_base_and_super_or_summary_rows_are_not_duplicates():
    s = core_specs() + [spec("Max FP32 TFLOPS", "1.88 TFLOPS", row=1),
                        spec("Max FP32 TFLOPS, Super mode", "2.4 TFLOPS", row=2)]
    assert run([ident()], s) == []


# ---------------------------------------------------------- missing core (4)

def test_missing_core_attribute_is_warning_not_error():
    s = [x for x in core_specs() if x.attribute_key != "memory_capacity"]
    (issue,) = run([ident()], s)
    assert (issue.code, issue.severity.value, issue.attribute_key) == \
           ("MISSING_CORE_ATTRIBUTE", "warning", "memory_capacity")


def test_module_core_attributes():
    issues = run([ident("mod", Category.MODULE)], core_specs("mod"))
    assert sorted(i.attribute_key for i in issues) == ["cpu_cores", "gpu_architecture", "gpu_cuda_cores"]


def test_expected_missing_values_raise_nothing():
    """No Tensor Cores / NVDLA / thermal rows on a module is normal, not an issue."""
    assert run([ident("mod", Category.MODULE)], core_specs("mod", MOD_CORE)) == []


def test_explicit_zero_is_valid():
    s = core_specs("mod", MOD_CORE) + [spec("Tensor Cores", "0", "mod", row=1)]
    assert run([ident("mod", Category.MODULE)], s) == []


def test_tops_without_precision_is_info():
    s = core_specs() + [spec("Max AI Performance (TOPS)", "21 TOPS", row=1)]
    (issue,) = run([ident()], s)
    assert (issue.code, issue.severity.value) == ("PERF_BASIS_NOT_STATED", "info")


def test_unresolved_category_skips_core_check():
    issues = run([ident(category=None, category_source=None)], core_specs()[:1])
    assert "MISSING_CORE_ATTRIBUTE" not in codes(issues)


# ------------------------------------------------------------- provenance (5)

def test_provenance_file_mismatch():
    s = core_specs() + [spec("USB Ports", "4", source="other.pdf")]
    assert "PROVENANCE_FILE_MISMATCH" in codes(run([ident()], s), "error")


def test_page_out_of_range():
    s = core_specs() + [spec("USB Ports", "4", page=3)]
    assert "PAGE_OUT_OF_RANGE" in codes(run([ident()], s), "error")


def test_value_not_on_page():
    s = core_specs() + [spec("USB Ports", "4", row=1)]
    texts = {"sys.pdf": {1: "I/O USB Ports 6"}}
    issues = run([ident()], s, page_texts=texts)
    assert [i.attribute_key for i in issues if i.code == "VALUE_NOT_ON_PAGE"][-1] == "usb_ports"


def test_summary_value_must_be_in_summary():
    s = core_specs() + [spec("Memory", "8 GB", region=SourceRegion.SUMMARY)]
    ok = run([ident()], s, summaries={"sys.pdf": "SoM, 8 GB LPDDR4"})
    bad = run([ident()], s, summaries={"sys.pdf": "SoM, 4 GB LPDDR4"})
    assert "VALUE_NOT_ON_PAGE" not in codes(ok) and "VALUE_NOT_ON_PAGE" in codes(bad, "error")


# ---------------------------------------------- unknown attributes / parsing (6, 7)

def test_unknown_attribute_reported_as_warning():
    s = core_specs() + [spec("Thunderbolt Ports", "2")]
    (issue,) = run([ident()], s)
    assert (issue.code, issue.severity.value, issue.attribute_key) == \
           ("UNKNOWN_ATTRIBUTE", "warning", "unmapped__thunderbolt_ports")


def test_parse_failure_reported_and_raw_kept():
    s = core_specs() + [spec("USB Ports", "four")]
    (issue,) = run([ident()], s)
    assert issue.code == "VALUE_PARSE_FAILED" and issue.details["value_raw"] == "four"


def test_invented_value_on_failed_parse_is_error():
    bad = spec("USB Ports", "four")
    bad.value_text = "4"
    assert "VALUE_INVENTED" in codes(run([ident()], core_specs() + [bad]), "error")


def test_unregistered_key_and_type_and_unit_inconsistency():
    a = spec("USB Ports", "4", row=1)
    a.attribute_key = "made_up_key"
    b = spec("Weight", "700 g", row=2)
    b.unit = "kg"
    c = spec("CAN Port Count", "1", row=3)
    object.__setattr__(c, "value_type", "number")  # bypass validation to simulate corruption
    found = codes(run([ident()], core_specs() + [a, b, c]), "error")
    assert {"UNREGISTERED_KEY", "UNIT_INCONSISTENT", "VALUE_TYPE_MISMATCH"} <= set(found)


# ------------------------------------------------- references and relationships (8, 9)

MODULE = ident("nano", Category.MODULE, product_name="Jetson Nano")


def test_valid_link_passes():
    sys = ident("sys", compute_module="Jetson Nano", compute_module_product_id="nano",
                module_relationship=ModuleRelationship.LINKED)
    assert run([MODULE, sys], core_specs("nano", MOD_CORE) + core_specs("sys")) == []


def test_reference_to_missing_or_non_module_product():
    dk = ident("dk", Category.DEV_KIT)
    sys = ident("sys", compute_module="Jetson Nano DK", compute_module_product_id="dk",
                module_relationship=ModuleRelationship.LINKED)
    ghost = ident("box", module_family_candidates=["nope"])
    found = codes(run([dk, sys, ghost], core_specs("dk") + core_specs("sys") + core_specs("box")), "error")
    assert found.count("INVALID_PRODUCT_REFERENCE") == 2


def test_inconsistent_relationship():
    bad = ident("sys", compute_module="Jetson Nano", module_relationship=ModuleRelationship.FAMILY_ONLY)
    mod_wrong = ident("mod", Category.MODULE, module_relationship=ModuleRelationship.NOT_STATED)
    found = codes(run([bad, mod_wrong], core_specs("sys") + core_specs("mod", MOD_CORE)), "error")
    assert found.count("INVALID_MODULE_RELATIONSHIP") == 2


def test_linked_module_memory_and_family_mismatch():
    sys = ident("sys", compute_module="Jetson Nano", compute_module_product_id="nano",
                compute_module_family="Jetson TX2", module_relationship=ModuleRelationship.LINKED)
    sys_specs = [spec("Memory", "16 GB", "sys", row=1),
                 spec("Compute Platforms", "NVIDIA Jetson", "sys", row=2),
                 spec("Compute Module Families", "Jetson TX2", "sys", row=3)]
    found = codes(run([MODULE, sys], core_specs("nano", MOD_CORE) + sys_specs), "warning")
    assert found == ["LINKED_MODULE_MEMORY_MISMATCH", "MODULE_FAMILY_MISMATCH"]


def test_family_candidate_differs_is_info():
    sys = ident("sys", module_family_candidates=["nano"])
    sys_specs = [spec("Memory", "16 GB", "sys", row=1)] + core_specs("sys")[:2]
    issues = run([MODULE, sys], core_specs("nano", MOD_CORE) + sys_specs)
    assert codes(issues) == ["FAMILY_CANDIDATE_DIFFERS"] and issues[0].severity.value == "info"


# --------------------------------------------------- whole catalog (10)

def test_duplicate_product_ids_and_files():
    a, b = ident("sys"), ident("sys")
    found = codes(run([a, b], core_specs()), "error")
    assert "DUPLICATE_PRODUCT" in found and "DUPLICATE_SOURCE_FILE" in found


def test_orphan_specification():
    assert "ORPHAN_SPECIFICATION" in codes(run([ident()], core_specs() + [spec("USB Ports", "4", "ghost")]))


def test_product_without_specs_is_error_unless_failed():
    assert codes(run([ident()], [])) == ["MISSING_CORE_ATTRIBUTE"] * 3 + ["NO_SPECIFICATIONS"]
    failed = validate_catalog(ValidationInput(identities=[ident()], specs=[], page_counts={},
                                              failed_files=frozenset({"sys.pdf"})))
    assert "NO_SPECIFICATIONS" not in codes(failed)


def test_validator_is_read_only():
    s = core_specs() + [spec("USB Ports", "four"), spec("Weight", "999999 g")]
    before = [x.model_dump() for x in s]
    run([ident()], s)
    assert [x.model_dump() for x in s] == before


def test_deterministic_and_counts():
    s = core_specs() + [spec("Thunderbolt Ports", "2"), spec("Max AI Performance (TOPS)", "21 TOPS")]
    a, b = run([ident()], s), run([ident()], s)
    assert a == b
    assert severity_counts(a) == {"error": 0, "warning": 1, "info": 1}
