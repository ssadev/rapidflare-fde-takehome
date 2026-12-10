import pytest

from rapidflare_fde.catalog.schema import Mode, ValueType
from rapidflare_fde.ingestion.attribute_registry import (
    REGISTRY,
    label_unit,
    resolve_label,
    table_labels,
    unmapped_key,
)

# Every (Spec type, Attribute) pair observed across the 20 datasheets (Phase 2 probe).
OBSERVED_LABELS = [
    ("Application", "Application Domains"),
    ("Compatibility", "Compute Module Families"), ("Compatibility", "Compute Modules"),
    ("Compatibility", "Compute Platforms"),
    ("Compliance", "Certifications"),
    ("Compute", "CPU Cores"), ("Compute", "GPU Architecture"), ("Compute", "GPU CUDA Cores"),
    ("Compute", "NVDLA Engines"), ("Compute", "Tensor Cores"),
    ("Connectivity", "Cellular"), ("Connectivity", "WiFi/Bluetooth"),
    ("Ecosystem", "Marketplace Listings"), ("Ecosystem", "Partner Programs"),
    ("Environmental", "Humidity Rating"),
    ("I/O", "CAN Bus"), ("I/O", "CAN Port Count"), ("I/O", "Digital I/O Channels (Total)"),
    ("I/O", "Digital IO"), ("I/O", "Digital Input Channels"), ("I/O", "Digital Output Channels"),
    ("I/O", "DisplayPort"), ("I/O", "Ethernet Ports"), ("I/O", "GMSL Camera Inputs"),
    ("I/O", "HDMI"), ("I/O", "M.2 Slot"), ("I/O", "M.2 Slot Count"),
    ("I/O", "M.2 Slots (Key / Size)"), ("I/O", "MIPI Camera Inputs"),
    ("I/O", "Max Ethernet Speed"), ("I/O", "Mini-PCIe Slot Count"),
    ("I/O", "PCIe Max Generation"), ("I/O", "PoE"), ("I/O", "PoE Port Count"),
    ("I/O", "SD/TF Card"), ("I/O", "SFP/QSFP Ports"), ("I/O", "SIM Slot"),
    ("I/O", "Serial COM"), ("I/O", "Serial Port Count"), ("I/O", "USB Ports"), ("I/O", "mPCIe"),
    ("Identity", "Device Type"), ("Identity", "Lifecycle Status"), ("Identity", "Manufacturer"),
    ("Identity", "Product Line"),
    ("Mechanical", "Dimensions"), ("Mechanical", "Form Factor"), ("Mechanical", "IP Rating"),
    ("Mechanical", "Mounting Type"), ("Mechanical", "Shock Rating"),
    ("Mechanical", "Vibration Rating"), ("Mechanical", "Weight"),
    ("Memory", "Memory"), ("Memory", "Memory Bandwidth (GB/s)"),
    ("Memory", "Memory Bandwidth, Super mode (GB/s)"), ("Memory", "Memory Type"),
    ("Performance", "AI Performance Basis"), ("Performance", "Max AI Performance (TOPS)"),
    ("Performance", "Max AI Performance, Super mode (TOPS)"),
    ("Performance", "Max FP32 TFLOPS"), ("Performance", "Max FP32 TFLOPS, Super mode"),
    ("Performance", "Max FP4 AI Performance (TFLOPS)"),
    ("Power", "Max Power Consumption"), ("Power", "PoE Standard"),
    ("Power", "PoE Total Power Budget (W)"), ("Power", "Power Envelope"),
    ("Power", "Power Envelope, Super mode"), ("Power", "Power Input"),
    ("Software", "SDK Support"),
    ("Storage", '2.5" Drive Bays'), ("Storage", "Onboard Storage"),
    ("Thermal", "Cooling"), ("Thermal", "Max Operating Temp (device)"),
    ("Thermal", "Min Operating Temp (device)"), ("Thermal", "Module Max Junction Temperature"),
    ("Thermal", "Module Max TTP Temperature"), ("Thermal", "Operating Temp Condition"),
]


def test_observed_vocabulary_is_77_labels():
    assert len(OBSERVED_LABELS) == 77
    assert len(set(OBSERVED_LABELS)) == 77


@pytest.mark.parametrize("group,label", OBSERVED_LABELS)
def test_every_observed_label_resolves(group, label):
    r = resolve_label(label)
    assert r.definition is not None, label
    assert r.definition.spec_group == group


def test_registry_table_labels_match_observed_exactly():
    assert sorted(table_labels()) == sorted(label for _, label in OBSERVED_LABELS)


def test_77_labels_map_to_73_keys():
    keys = {resolve_label(label).definition.key for _, label in OBSERVED_LABELS}
    assert len(keys) == 73


@pytest.mark.parametrize(
    "label,key,mode",
    [
        ("Memory Bandwidth (GB/s)", "memory_bandwidth", Mode.BASE),
        ("Memory Bandwidth, Super mode (GB/s)", "memory_bandwidth", Mode.SUPER),
        ("Max AI Performance (TOPS)", "ai_perf_tops", Mode.BASE),
        ("Max AI Performance, Super mode (TOPS)", "ai_perf_tops", Mode.SUPER),
        ("Max FP32 TFLOPS", "fp32_tflops", Mode.BASE),
        ("Max FP32 TFLOPS, Super mode", "fp32_tflops", Mode.SUPER),
        ("Power Envelope", "power_envelope", Mode.BASE),
        ("Power Envelope, Super mode", "power_envelope", Mode.SUPER),
    ],
)
def test_super_mode_labels_share_key(label, key, mode):
    r = resolve_label(label)
    assert (r.definition.key, r.mode) == (key, mode)


def test_wrapped_label_whitespace_and_case_tolerant():
    r = resolve_label("Max AI Performance, Super mode\n(TOPS)")
    assert r.definition.key == "ai_perf_tops" and r.mode is Mode.SUPER
    assert resolve_label("gpu  cuda cores").definition.key == "gpu_cuda_cores"


def test_unseen_super_variant_falls_back_to_base_key():
    r = resolve_label("Max FP4 AI Performance, Super mode (TFLOPS)")
    assert r.definition.key == "fp4_tflops" and r.mode is Mode.SUPER


def test_unknown_label():
    r = resolve_label("Thunderbolt Ports")
    assert r.definition is None and r.mode is Mode.BASE
    assert unmapped_key("Thunderbolt Ports") == "unmapped__thunderbolt_ports"
    assert unmapped_key('2.5" Bays (Hot-swap)') == "unmapped__2_5_bays_hot_swap"


@pytest.mark.parametrize(
    "label,unit",
    [
        ("Memory Bandwidth (GB/s)", "GB/s"),
        ("Max AI Performance, Super mode (TOPS)", "TOPS"),
        ("PoE Total Power Budget (W)", "W"),
        ("Max FP4 AI Performance (TFLOPS)", "TFLOPS"),
        ("Digital I/O Channels (Total)", None),
        ("Max Operating Temp (device)", None),
        ("M.2 Slots (Key / Size)", None),
        ("Memory", None),
    ],
)
def test_label_unit(label, unit):
    assert label_unit(label) == unit


# --- semantic guards ------------------------------------------------------------

def test_temperatures_are_distinct_keys_and_families():
    fam = {k: REGISTRY[k].metric_family for k in
           ("module_ttp_max", "module_tj_max", "device_op_temp_max", "device_op_temp_min")}
    assert fam["module_ttp_max"] != fam["module_tj_max"]
    assert fam["module_tj_max"] != fam["device_op_temp_max"]
    assert fam["device_op_temp_max"] == fam["device_op_temp_min"]


def test_fp4_not_comparable_with_tops_or_fp32():
    families = {REGISTRY[k].metric_family for k in ("ai_perf_tops", "fp4_tflops", "fp32_tflops")}
    assert len(families) == 3


def test_power_envelope_vs_system_power_distinct():
    assert REGISTRY["power_envelope"].metric_family != REGISTRY["max_power_consumption"].metric_family


def test_wide_columns_unique_and_super_columns_separate():
    cols = REGISTRY["ai_perf_tops"].product_columns
    assert cols == {Mode.BASE: "ai_tops", Mode.SUPER: "ai_tops_super"}
    assert REGISTRY["power_envelope"].product_columns[Mode.SUPER] == "power_super_{bound}_w"


def test_booleans_and_counts_are_separate_keys():
    assert REGISTRY["has_poe"].value_type is ValueType.BOOLEAN
    assert REGISTRY["poe_ports"].value_type is ValueType.INTEGER


def test_enum_definitions_have_allowed_values():
    for d in REGISTRY.values():
        if d.value_type is ValueType.ENUM and d.key not in {"ip_rating"}:
            assert d.allowed_values, d.key


def test_range_columns_use_bound_template():
    for d in REGISTRY.values():
        if d.value_type is ValueType.RANGE:
            assert all("{bound}" in c for c in d.product_columns.values()), d.key
