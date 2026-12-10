"""Normaliser tests. Raw strings are taken verbatim from the 20 datasheets."""

import pytest

from rapidflare_fde.catalog.schema import Mode, Provenance, SourceRegion, ValueType
from rapidflare_fde.ingestion.normalizer import (
    ParseError,
    clean,
    normalize_row,
    parse_bool,
    parse_dimensions,
    parse_ethernet_speed,
    parse_form_factor,
    parse_humidity,
    parse_list,
    parse_number,
    parse_perf_basis,
    parse_range,
    parse_sdk,
)

PROV = Provenance(source_file="X.pdf", page=2, region=SourceRegion.TABLE, table_row=5,
                  method="pdfplumber.table")


def norm(group, label, value):
    return normalize_row(product_id="p", spec_group=group, attribute_raw=label,
                         value_raw=value, provenance=PROV)


# ------------------------------------------------------------------ primitives

def test_clean_joins_wraps_and_nbsp():
    assert clean("1 Grms, IEC 60068-2-64, random, 5 ~ 500 Hz, 1\nhr/axis") == \
        "1 Grms, IEC 60068-2-64, random, 5 ~ 500 Hz, 1 hr/axis"
    assert clean("8 GB ") == "8 GB"


@pytest.mark.parametrize(
    "raw,value,unit",
    [
        ("1,792", 1792, None), ("128", 128, None), ("204.8", 204.8, None),
        ("0.236 TFLOPS", 0.236, "TFLOPS"), ("1,035 TOPS", 1035, "TOPS"),
        ("2,070 TFLOPS", 2070, "TFLOPS"), ("80 °C", 80, "°C"), ("-25 °C", -25, "°C"),
        ("−20 °C", -20, "°C"), ("0 °C", 0, "°C"), ("64 GB", 64, "GB"),
        ("2,700 g", 2700, "g"), ("30 W", 30, "W"), ("0", 0, None),
    ],
)
def test_parse_number(raw, value, unit):
    got, got_unit = parse_number(raw)
    assert got == value and type(got) is type(value) and got_unit == unit


@pytest.mark.parametrize("raw", ["Yes", "LPDDR5", "15–40 W", "", "1,79,2"])
def test_parse_number_rejects(raw):
    with pytest.raises(ParseError):
        parse_number(raw)


@pytest.mark.parametrize(
    "raw,lo,hi,unit",
    [
        ("15–40 W", 15, 40, "W"), ("40-130 W", 40, 130, "W"), ("7.5–15 W", 7.5, 15, "W"),
        ("12–24 V", 12, 24, "V"), ("8–35 V", 8, 35, "V"), ("-20–60 °C", -20, 60, "°C"),
        ("9 - 50 V", 9, 50, "V"),
    ],
)
def test_parse_range(raw, lo, hi, unit):
    assert parse_range(raw) == (lo, hi, unit)


@pytest.mark.parametrize("raw", ["40–15 W", "15 W", "-25 °C", "Yes"])
def test_parse_range_rejects(raw):
    with pytest.raises(ParseError):
        parse_range(raw)


def test_parse_bool_never_defaults_false():
    assert parse_bool("Yes") is True and parse_bool("no") is False
    with pytest.raises(ParseError):
        parse_bool("Optional")


def test_parse_list():
    assert parse_list("CE, FCC Class A, EN 55032, EN 55035, MIL-STD-810G") == \
        ["CE", "FCC Class A", "EN 55032", "EN 55035", "MIL-STD-810G"]
    assert parse_list("Desktop, DIN rail, Wall mount, VESA") == \
        ["Desktop", "DIN rail", "Wall mount", "VESA"]
    assert parse_list("railway") == ["railway"]
    with pytest.raises(ParseError):
        parse_list(" , ")


@pytest.mark.parametrize(
    "raw,parts",
    [
        ("243.19 × 112.4 × 56.88 mm", [243.19, 112.4, 56.88]),
        ("115 × 41 × 227.2 mm", [115, 41, 227.2]),  # printed order kept, not sorted
        ("100x87mm", [100, 87]),
    ],
)
def test_parse_dimensions(raw, parts):
    assert parse_dimensions(raw)[0] == parts


def test_parse_form_factor():
    assert parse_form_factor("699-pin B2B (100x87mm)") == \
        ([100.0, 87.0], {"pins": "699", "connector": "B2B"})
    assert parse_form_factor("260-pin SO-DIMM (69.6x45mm)") == \
        ([69.6, 45.0], {"pins": "260", "connector": "SO-DIMM"})
    with pytest.raises(ParseError):
        parse_form_factor("Mini-ITX")


def test_parse_ethernet_speed():
    assert parse_ethernet_speed("1GbE") == 1
    assert parse_ethernet_speed("25GbE") == 25
    assert parse_ethernet_speed("2.5GbE") == 2.5
    with pytest.raises(ParseError):
        parse_ethernet_speed("Gigabit")


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("INT8 TOPS (sparse, Base)", {"precision": "INT8", "sparsity": "sparse", "basis_mode": "Base"}),
        ("INT8 TOPS (dense)", {"precision": "INT8", "sparsity": "dense"}),
        ("TOPS", {}),
    ],
)
def test_parse_perf_basis(raw, expected):
    assert parse_perf_basis(raw) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("10%~90%, non-condensing", {"rh_min": "10", "rh_max": "90"}),
        ("5% ~ 95% non-condensing", {"rh_min": "5", "rh_max": "95"}),
        ("95% @ 40 °C (non-condensing)", {"rh_max": "95"}),
        ("95% @ 40°C (104°F) (non-condensing)", {"rh_max": "95"}),
        ("non-condensing", {}),
    ],
)
def test_parse_humidity(raw, expected):
    assert parse_humidity(raw) == expected


def test_parse_sdk():
    assert parse_sdk("JetPack 5.1.3") == {"jetpack_version": "5.1.3"}
    assert parse_sdk("Ubuntu 22.04") == {}


# ---------------------------------------------------------------- normalize_row

def test_integer_count():
    s = norm("Compute", "GPU CUDA Cores", "1,792").spec
    assert (s.attribute_key, s.value_num, s.unit, s.value_type) == \
        ("gpu_cuda_cores", 1792, "cores", ValueType.INTEGER)
    assert isinstance(s.value_num, int) and s.value_raw == "1,792"


def test_explicit_zero_kept():
    s = norm("Compute", "Tensor Cores", "0").spec
    assert s.value_num == 0 and not s.warnings


def test_unit_from_label():
    s = norm("Memory", "Memory Bandwidth (GB/s)", "204.8").spec
    assert (s.value_num, s.unit, s.mode) == (204.8, "GB/s", Mode.BASE)


def test_super_mode_row():
    r = norm("Performance", "Max AI Performance, Super mode\n(TOPS)", "157 TOPS")
    s = r.spec
    assert (s.attribute_key, s.mode, s.value_num, s.unit) == ("ai_perf_tops", Mode.SUPER, 157, "TOPS")
    assert s.attribute_raw == "Max AI Performance, Super mode (TOPS)"
    assert not r.issues


def test_super_power_range():
    s = norm("Power", "Power Envelope, Super mode", "7–25 W").spec
    assert (s.attribute_key, s.mode, s.value_min, s.value_max, s.unit) == \
        ("power_envelope", Mode.SUPER, 7, 25, "W")


def test_label_and_value_unit_agree():
    r = norm("Power", "PoE Total Power Budget (W)", "30 W")
    assert r.spec.value_num == 30 and r.spec.unit == "W" and not r.issues


def test_unit_mismatch_is_flagged_not_converted():
    r = norm("Memory", "Memory", "8192 MB")
    assert r.spec.value_num == 8192 and r.spec.unit == "MB"
    assert "UNIT_MISMATCH" in r.spec.warnings


def test_label_value_unit_conflict():
    r = norm("Performance", "Max AI Performance (TOPS)", "70 TFLOPS")
    assert "UNIT_MISMATCH" in r.spec.warnings


def test_unit_assumed_when_absent():
    r = norm("Mechanical", "Weight", "700")
    assert r.spec.unit == "g" and r.spec.warnings == ["UNIT_ASSUMED"]


@pytest.mark.parametrize(
    "label,raw,key,value",
    [
        ("Module Max TTP Temperature", "80 °C", "module_ttp_max", 80),
        ("Module Max Junction Temperature", "105 °C", "module_tj_max", 105),
        ("Max Operating Temp (device)", "35 °C", "device_op_temp_max", 35),
        ("Min Operating Temp (device)", "-25 °C", "device_op_temp_min", -25),
    ],
)
def test_temperatures_map_to_distinct_keys(label, raw, key, value):
    s = norm("Thermal", label, raw).spec
    assert (s.attribute_key, s.value_num, s.unit) == (key, value, "°C")


def test_boolean_yes():
    s = norm("I/O", "PoE", "Yes").spec
    assert s.attribute_key == "has_poe" and s.value_bool is True


def test_enum_known_and_unexpected():
    assert not norm("Memory", "Memory Type", "LPDDR5X").issues
    r = norm("Memory", "Memory Type", "HBM3")
    assert r.spec.value_text == "HBM3" and "UNEXPECTED_ENUM_VALUE" in r.spec.warnings


def test_ethernet_speed_row():
    s = norm("I/O", "Max Ethernet Speed", "25GbE").spec
    assert (s.value_num, s.unit) == (25, "Gbps")


def test_form_factor_row():
    s = norm("Mechanical", "Form Factor", "699-pin B2B (100x87mm)").spec
    assert s.value_parts == [100.0, 87.0] and s.qualifiers == {"pins": "699", "connector": "B2B"}


def test_dimensions_row():
    s = norm("Mechanical", "Dimensions", "173 × 230 × 66 mm").spec
    assert s.value_parts == [173, 230, 66] and s.unit == "mm"


def test_list_row_and_wrapped_value():
    s = norm("Compliance", "Certifications", "CE, FCC Class A, EN 55032, EN 55035,\nMIL-STD-810G").spec
    assert s.value_list[-1] == "MIL-STD-810G" and len(s.value_list) == 5


def test_text_row_keeps_standard_text():
    s = norm("Mechanical", "Vibration Rating",
             "MIL-STD-810G, Method 514.7, Procedure I,\nCategory 4").spec
    assert s.value_text == "MIL-STD-810G, Method 514.7, Procedure I, Category 4"


def test_perf_basis_row():
    s = norm("Performance", "AI Performance Basis", "INT8 TOPS (sparse, Base)").spec
    assert s.qualifiers == {"precision": "INT8", "sparsity": "sparse", "basis_mode": "Base"}


def test_humidity_row():
    s = norm("Environmental", "Humidity Rating", "5% ~ 95% non-condensing").spec
    assert s.qualifiers == {"rh_min": "5", "rh_max": "95"} and s.unit == "%RH"


def test_sdk_row():
    s = norm("Software", "SDK Support", "JetPack 6.2").spec
    assert s.value_text == "JetPack 6.2" and s.qualifiers == {"jetpack_version": "6.2"}


def test_parse_failure_keeps_raw_and_flags():
    r = norm("Compute", "CPU Cores", "eight")
    s = r.spec
    assert s.value_raw == "eight" and s.value_num is None
    assert s.warnings == ["VALUE_PARSE_FAILED"]
    assert r.issues[0].code == "VALUE_PARSE_FAILED" and r.issues[0].page == 2


def test_integer_type_rejects_decimal():
    assert norm("I/O", "USB Ports", "4.5").spec.warnings == ["VALUE_PARSE_FAILED"]


def test_unknown_label_kept_as_unmapped_text():
    r = norm("I/O", "Thunderbolt Ports", "2")
    s = r.spec
    assert s.attribute_key == "unmapped__thunderbolt_ports"
    assert s.value_type is ValueType.TEXT and s.value_text == "2"
    assert s.warnings == ["UNKNOWN_ATTRIBUTE"] and r.issues[0].code == "UNKNOWN_ATTRIBUTE"


def test_provenance_carried_through():
    s = norm("Memory", "Memory", "8 GB").spec
    assert s.provenance.page == 2 and s.provenance.table_row == 5


def test_summary_definition_with_unit_alias():
    from rapidflare_fde.ingestion.attribute_registry import REGISTRY
    prov = Provenance(source_file="X.pdf", page=1, region=SourceRegion.SUMMARY, method="regex:S04")
    s = normalize_row(product_id="p", spec_group="Performance", attribute_raw="FP16 (summary)",
                      value_raw="472 GFLOPS", provenance=prov,
                      definition=REGISTRY["fp16_tflops"]).spec
    assert s.value_num == pytest.approx(0.472) and s.unit == "TFLOPS"
    assert s.qualifiers == {"converted_from": "GFLOPS"} and s.value_raw == "472 GFLOPS"
