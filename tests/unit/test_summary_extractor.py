import pytest

from rapidflare_fde.catalog.schema import Mode, Provenance, SourceRegion, ValueType
from rapidflare_fde.ingestion.normalizer import normalize_row
from rapidflare_fde.ingestion.summary_extractor import (
    RULES,
    ClaimStatus,
    extract_summary,
    resolve_claims,
)


def ex(summary):
    return extract_summary(summary, product_id="p", source_file="X.pdf", page=1)


def facts(summary):
    return {s.attribute_key: s for s in ex(summary).facts}


def table(*rows):
    """rows: (label, value) -> normalised table specs."""
    out = []
    for i, (label, value) in enumerate(rows, 1):
        prov = Provenance(source_file="X.pdf", page=1, region=SourceRegion.TABLE, table_row=i,
                          method="pdfplumber.table")
        out.append(normalize_row(product_id="p", spec_group="G", attribute_raw=label,
                                 value_raw=value, provenance=prov).spec)
    return out


def resolve(summary, specs):
    e = ex(summary)
    rows, issues = resolve_claims(e.claims, specs, product_id="p", source_file="X.pdf", page=1)
    return e, rows, issues


# ------------------------------------------------------------------ fact rules

def test_s01_lifecycle_until():
    s = facts("IGX kit with BMC; 10-year lifecycle (until 2033).")["lifecycle_until"]
    assert s.value_num == 2033 and s.qualifiers == {"commitment_years": "10"}
    assert s.value_raw == "10-year lifecycle (until 2033)" and s.unit == "year"
    assert "lifecycle_until" not in facts("Long lifecycle support.")


def test_s02_part_numbers_mentioned():
    s = facts("module (P/N 900-23834-0080-000) vs Jetson T5000 (P/N 900-13834-0080-001)")[
        "part_numbers_mentioned"]
    assert s.value_list == ["900-23834-0080-000", "900-13834-0080-001"]
    assert "related SKUs" in s.qualifiers["note"]
    assert "part_numbers_mentioned" not in facts("P/N 123")          # too short


@pytest.mark.parametrize(
    "text,value,converted",
    [("Entry SoM; 472 GFLOPS FP16, 128 CUDA cores", 0.472, "GFLOPS"),
     ("Pascal SoM; 1.33 TFLOPS FP16, 256 CUDA", 1.33, None)],
)
def test_s04_fp16_with_conversion(text, value, converted):
    s = facts(text)["fp16_tflops"]
    assert s.value_num == pytest.approx(value) and s.unit == "TFLOPS"
    assert s.qualifiers.get("converted_from") == converted
    assert s.qualifiers["precision"] == "FP16"
    assert s.value_raw in text                                      # raw kept as printed


@pytest.mark.parametrize(
    "text,cpu",
    [("1792 CUDA + 56 Tensor cores, 8-core Cortex-A78AE, 32GB", "8-core Cortex-A78AE"),
     ("256 CUDA cores, dual-Denver + 4-core Cortex-A57, 8GB", "dual-Denver + 4-core Cortex-A57"),
     ("2560-core Blackwell GPU, 14-core Neoverse-V3AE, 128GB", "14-core Neoverse-V3AE"),
     ("8-core Carmel, 32GB LPDDR4x", "8-core Carmel")],
)
def test_s07_cpu_type(text, cpu):
    s = facts(text)["cpu_type"]
    assert s.value_text == cpu and s.value_type is ValueType.TEXT


def test_s07_rejects_gpu_core_count():
    assert "cpu_type" not in facts("2560-core Blackwell GPU, 128GB LPDDR5X")


def test_s09_price_with_info_issue():
    e = ex("Compact dev kit (67 TOPS Super mode), $249; reference carrier")
    s = {f.attribute_key: f for f in e.facts}["list_price_usd"]
    assert (s.value_num, s.unit, s.value_raw) == (249, "USD", "$249")
    assert e.issues[0].code == "PRICE_FROM_SUMMARY"


def test_facts_have_summary_provenance():
    s = facts("8-core Carmel")["cpu_type"]
    assert s.provenance.region is SourceRegion.SUMMARY and s.provenance.page == 1
    assert s.provenance.method == "regex:S07" and s.provenance.table_row is None


def test_no_summary_gives_nothing():
    assert ex(None).facts == [] and ex("").claims == []
    assert extract_summary("8-core Carmel", product_id="p", source_file="X", page=None).facts == []


# ------------------------------------------------------------------ claim rules

def claims(text):
    return [(c.rule, [(t.key, t.value) for t in c.targets], c.mode_hint, c.qualifiers)
            for c in ex(text).claims]


def test_s03_claims():
    got = claims("up to 157 INT8 TOPS (Super mode), and 2070 FP4 TFLOPS (sparse), 200 INT8 TOPS (sparse)")
    assert got == [
        ("S03", [("ai_perf_tops", 157)], Mode.SUPER, {"precision": "INT8"}),
        ("S03", [("fp4_tflops", 2070)], None, {"precision": "FP4", "sparsity": "sparse"}),
        ("S03", [("ai_perf_tops", 200)], None, {"precision": "INT8", "sparsity": "sparse"}),
    ]


def test_s03_ignores_unmapped_precision_and_bare_tops():
    assert claims("117 TOPS, 500 FP8 TOPS") == []


def test_s05_power_ranges():
    assert claims("8GB, 15–40W.")[-1] == ("S05", [("power_envelope", (15, 40))], None, {})
    assert ("S05", [("power_envelope", (40, 130))], None, {}) in claims("4x 25GbE, 40-130 W;")
    assert ("S05", [("power_envelope", (7.5, 15))], None, {}) in claims("8GB LPDDR4, 7.5–15W.")


def test_s06_memory_and_bandwidth():
    got = claims("8GB LPDDR5 (102 GB/s)")
    assert ("S06", [("memory_capacity", 8)], None, {}) in got
    assert ("S06", [("memory_bandwidth", 102)], None, {}) in got


def test_s08_core_counts():
    got = claims("1024 CUDA + 32 Tensor cores")
    assert got == [("S08", [("gpu_cuda_cores", 1024)], None, {}),
                   ("S08", [("gpu_tensor_cores", 32)], None, {})]


@pytest.mark.parametrize("text,lo,hi", [("12-24 VDC, -25 to +80 °C.", -25, 80),
                                        ("IP40, shock 50G, -20~60C, 128GB", -20, 60)])
def test_s10_operating_temperature(text, lo, hi):
    got = [c for c in claims(text) if c[0] == "S10"]
    assert got == [("S10", [("device_op_temp_min", lo), ("device_op_temp_max", hi)], None, {})]


def test_s10_ignores_frequency_ranges():
    assert [c for c in claims("random, 5 ~ 500 Hz") if c[0] == "S10"] == []


@pytest.mark.parametrize("text,lo,hi", [("M.2, 12-24 VDC, -25", 12, 24), ("CAN, 9-50V.", 9, 50)])
def test_s11_input_voltage(text, lo, hi):
    assert ("S11", [("power_input_voltage", (lo, hi))], None, {}) in claims(text)


def test_all_eleven_rules_registered():
    assert {r[:3] for r in RULES} == {f"S{i:02d}" for i in range(1, 12)}


# ------------------------------------------------------------------- resolution

SUPER_TABLE = table(
    ("Power Envelope", "7–15 W"), ("Power Envelope, Super mode", "7–25 W"),
    ("Memory", "8 GB"), ("Memory Bandwidth (GB/s)", "68"),
    ("Memory Bandwidth, Super mode (GB/s)", "102"),
    ("Max AI Performance (TOPS)", "40 TOPS"), ("Max AI Performance, Super mode (TOPS)", "67 TOPS"),
    ("GPU CUDA Cores", "1,024"), ("Tensor Cores", "32"),
)
NANO_SUMMARY = ("Entry Ampere SoM; up to 67 INT8 TOPS (Super mode), 1024 CUDA + 32 Tensor cores, "
                "6-core Cortex-A78AE, 8GB LPDDR5 (102 GB/s), 7–25W.")


def test_super_mode_figures_match_super_rows_without_conflict():
    e, rows, issues = resolve(NANO_SUMMARY, SUPER_TABLE)
    assert rows == [] and issues == []
    by_rule = {(c.rule, c.targets[0].key): c for c in e.claims}
    assert all(c.status is ClaimStatus.MATCHED for c in e.claims)
    assert by_rule[("S05", "power_envelope")].matched_mode is Mode.SUPER
    assert by_rule[("S06", "memory_bandwidth")].matched_mode is Mode.SUPER
    assert by_rule[("S06", "memory_capacity")].matched_mode is Mode.BASE
    assert by_rule[("S03", "ai_perf_tops")].matched_mode is Mode.SUPER


def test_s03_match_adds_basis_qualifiers_without_changing_value():
    specs = table(("Max AI Performance (TOPS)", "40 TOPS"),
                  ("Max AI Performance, Super mode (TOPS)", "67 TOPS"))
    resolve(NANO_SUMMARY, specs)
    base, sup = specs
    assert sup.value_num == 67 and sup.value_raw == "67 TOPS"
    assert sup.qualifiers == {"precision": "INT8", "basis_source": "summary"}
    assert base.qualifiers == {}


def test_mode_hint_is_strict():
    """'67 INT8 TOPS (Super mode)' must not match a base row of 67."""
    _, rows, issues = resolve("up to 67 INT8 TOPS (Super mode)",
                              table(("Max AI Performance (TOPS)", "67 TOPS")))
    assert issues[0].code == "SUMMARY_TABLE_CONFLICT"


def test_conflict_keeps_table_and_records_both_values():
    specs = table(("Memory Bandwidth (GB/s)", "68"))
    e, rows, issues = resolve("8GB LPDDR5 (99 GB/s)", specs)
    assert specs[0].value_num == 68 and specs[0].value_raw == "68"            # untouched
    (issue,) = [i for i in issues if i.code == "SUMMARY_TABLE_CONFLICT"]
    assert issue.effective_severity.value == "warning" and issue.page == 1
    assert issue.details["summary_value"] == "99" and issue.details["table[memory_bandwidth:base]"] == "68"
    (row,) = [r for r in rows if r.attribute_key == "memory_bandwidth"]
    assert row.value_num == 99 and row.provenance.region is SourceRegion.SUMMARY
    assert row.warnings == ["SUMMARY_TABLE_CONFLICT"] and row.value_raw == "(99 GB/s)"


def test_summary_only_claim_written_as_fact():
    _, rows, issues = resolve("up to 2070 FP4 TFLOPS (sparse)", table(("Memory", "8 GB")))
    assert issues[0].code == "SUMMARY_ONLY_FACT" and issues[0].effective_severity.value == "info"
    (row,) = rows
    assert (row.attribute_key, row.value_num, row.unit) == ("fp4_tflops", 2070, "TFLOPS")
    assert row.qualifiers["sparsity"] == "sparse" and row.qualifiers["claim_of"] == "fp4_tflops"


def test_temperature_claim_needs_both_bounds():
    ok = table(("Min Operating Temp (device)", "-25 °C"), ("Max Operating Temp (device)", "80 °C"))
    e, _, issues = resolve("RS-485, -25 to +80 °C.", ok)
    assert issues == [] and all(c.status is ClaimStatus.MATCHED for c in e.claims)
    bad = table(("Min Operating Temp (device)", "-20 °C"), ("Max Operating Temp (device)", "80 °C"))
    _, rows, issues = resolve("-25 to +80 °C.", bad)
    assert [i.code for i in issues] == ["SUMMARY_TABLE_CONFLICT"]
    assert {r.attribute_key for r in rows} == {"device_op_temp_min", "device_op_temp_max"}


def test_range_conflict():
    _, rows, issues = resolve("Ampere SoM, 15–60W.", table(("Power Envelope", "15–40 W")))
    assert issues[0].code == "SUMMARY_TABLE_CONFLICT"
    assert (rows[0].value_min, rows[0].value_max) == (15, 60)


def test_basis_conflict_reported_table_kept():
    specs = table(("Max AI Performance (TOPS)", "22 TOPS"))
    specs[0].qualifiers = {"precision": "INT8", "sparsity": "dense", "basis_source": "table"}
    _, _, issues = resolve("up to 22 INT8 TOPS (sparse)", specs)
    assert [i.code for i in issues] == ["BASIS_CONFLICT"]
    assert specs[0].qualifiers["sparsity"] == "dense"


def test_failed_parse_rows_are_not_used_for_matching():
    specs = table(("Memory", "lots"))
    _, rows, issues = resolve("8GB LPDDR5", specs)
    assert issues[0].code == "SUMMARY_ONLY_FACT"
