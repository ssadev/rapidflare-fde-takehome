"""Attribute registry: the single source of attribute knowledge.

Maps every raw datasheet label to a canonical key + operating mode, and declares
each attribute's value type, canonical unit, comparability family and the
Products column it feeds. See docs/normalization_rules.md section 4.

Nothing here is product data. These are rules about *labels*, so supporting a new
vendor vocabulary means editing this file, not the parser.

Wide-column templates: for RANGE attributes the column name contains ``{bound}``,
which the Products view expands to ``min`` and ``max``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from rapidflare_fde.catalog.schema import AttributeDefinition, Category, Mode, ValueType

ALL = frozenset(Category)
MODULES = frozenset({Category.MODULE, Category.DEV_KIT, Category.BOARD_KIT})
SYSTEMS = frozenset({Category.EDGE_SYSTEM, Category.DEV_KIT})

I, N, R, B, E, L, T, D, F = (
    ValueType.INTEGER, ValueType.NUMBER, ValueType.RANGE, ValueType.BOOLEAN,
    ValueType.ENUM, ValueType.LIST, ValueType.TEXT, ValueType.DIMENSIONS,
    ValueType.FORM_FACTOR,
)

SUPER_SUFFIX = ", Super mode"
# Units that may appear as a trailing "(unit)" in a label. Other parentheticals,
# such as "(Total)", "(device)" or "(Key / Size)", are part of the label itself.
LABEL_UNITS = ("GB/s", "TOPS", "TFLOPS", "GFLOPS", "W", "V", "GB", "°C", "g", "mm")
_LABEL_UNIT_RE = re.compile(r"\s*\((" + "|".join(re.escape(u) for u in LABEL_UNITS) + r")\)\s*$")


def _a(
    key: str,
    display: str,
    group: str,
    labels: str | dict[str, Mode] | None,
    vtype: ValueType,
    desc: str,
    *,
    unit: str | None = None,
    family: str | None = None,
    allowed: list[str] | None = None,
    applies: frozenset[Category] = ALL,
    core: frozenset[Category] = frozenset(),
    cols: dict[Mode, str] | str | None = None,
    aliases: dict[str, float] | None = None,
) -> AttributeDefinition:
    if labels is None:
        raw_labels: dict[str, Mode] = {}
    elif isinstance(labels, str):
        raw_labels = {labels: Mode.BASE}
    else:
        raw_labels = labels
    if isinstance(cols, str):
        cols = {Mode.BASE: cols}
    return AttributeDefinition(
        key=key, display_name=display, spec_group=group, raw_labels=raw_labels,
        value_type=vtype, canonical_unit=unit, unit_aliases=aliases or {},
        metric_family=family, allowed_values=allowed, applies_to=set(applies),
        core_for=set(core), product_columns=cols or {}, description=desc,
    )


def _base_super(label: str, unit_suffix: str = "") -> dict[str, Mode]:
    """Base label plus its ', Super mode' variant, e.g. 'X (GB/s)' / 'X, Super mode (GB/s)'."""
    return {f"{label}{unit_suffix}": Mode.BASE, f"{label}{SUPER_SUFFIX}{unit_suffix}": Mode.SUPER}


_DEFINITIONS: list[AttributeDefinition] = [
    # ---------------------------------------------------------------- Identity
    _a("device_type", "Device type", "Identity", "Device Type", E,
       "Device class as printed by the manufacturer (NVIDIA datasheets only). Drives `category`.",
       allowed=["System-on-Module", "Developer Kit", "Board Kit"], cols="device_type"),
    _a("manufacturer", "Manufacturer", "Identity", "Manufacturer", T,
       "Manufacturer as printed in the spec table (partner datasheets only).",
       cols=None),  # Product.manufacturer is resolved by product_parser
    _a("product_line", "Product line", "Identity", "Product Line", T,
       "Manufacturer's product line or series.", applies=SYSTEMS, cols="product_line"),
    _a("lifecycle_status", "Lifecycle status", "Identity", "Lifecycle Status", E,
       "Production status as printed. Absent means not stated, never assumed Active.",
       allowed=["Active", "EOL"], cols="lifecycle_status"),
    # ----------------------------------------------------------- Compatibility
    _a("compute_platform", "Compute platform", "Compatibility", "Compute Platforms", E,
       "NVIDIA platform family the product belongs to or is built on.",
       allowed=["NVIDIA Jetson", "NVIDIA IGX"], core=ALL, cols="compute_platform"),
    _a("compute_module_family", "Compute module family", "Compatibility",
       "Compute Module Families", T,
       "Module family the product is, or is built on (e.g. 'Jetson Orin NX').",
       core=ALL, cols="module_family"),
    _a("compute_module", "Compute module", "Compatibility", "Compute Modules", T,
       "Specific NVIDIA module inside a partner system. Linked to a catalog product when "
       "the name matches exactly.", applies=SYSTEMS, cols="compute_module"),
    # ----------------------------------------------------------------- Compute
    _a("cpu_cores", "CPU cores", "Compute", "CPU Cores", I,
       "Total CPU core count (all clusters).", unit="cores", applies=MODULES,
       core=frozenset({Category.MODULE}), cols="cpu_cores"),
    _a("gpu_cuda_cores", "GPU CUDA cores", "Compute", "GPU CUDA Cores", I,
       "Number of CUDA cores in the integrated GPU.", unit="cores", applies=MODULES,
       core=frozenset({Category.MODULE}), cols="cuda_cores"),
    _a("gpu_tensor_cores", "GPU Tensor cores", "Compute", "Tensor Cores", I,
       "Number of Tensor cores. An explicit 0 means none; a missing row means not stated.",
       unit="cores", applies=MODULES, cols="tensor_cores"),
    _a("nvdla_engines", "NVDLA engines", "Compute", "NVDLA Engines", I,
       "Number of NVIDIA Deep Learning Accelerator engines. 0 = none; missing = not stated.",
       unit="engines", applies=MODULES, cols="nvdla_engines"),
    _a("gpu_architecture", "GPU architecture", "Compute", "GPU Architecture", E,
       "NVIDIA GPU microarchitecture.",
       allowed=["Maxwell", "Pascal", "Volta", "Ampere", "Blackwell"], applies=MODULES,
       core=frozenset({Category.MODULE}), cols="gpu_architecture"),
    _a("cpu_type", "CPU type", "Compute", None, T,
       "CPU core type from the summary paragraph (e.g. '8-core Cortex-A78AE'). Summary-derived.",
       applies=MODULES, cols="cpu_type"),
    # ------------------------------------------------------------------ Memory
    _a("memory_capacity", "Memory capacity", "Memory", "Memory", N,
       "DRAM capacity. Module DRAM for modules/kits; system RAM for partner systems.",
       unit="GB", core=ALL, cols="memory_gb"),
    _a("memory_type", "Memory type", "Memory", "Memory Type", E,
       "DRAM technology.", allowed=["LPDDR4", "LPDDR4x", "LPDDR5", "LPDDR5X"],
       applies=MODULES, cols="memory_type"),
    _a("memory_bandwidth", "Memory bandwidth", "Memory",
       _base_super("Memory Bandwidth", " (GB/s)"), N,
       "Peak DRAM bandwidth. Base and Super-mode values are separate rows.",
       unit="GB/s", family="memory_bandwidth", applies=MODULES,
       cols={Mode.BASE: "memory_bw_gbps", Mode.SUPER: "memory_bw_super_gbps"}),
    # ----------------------------------------------------------------- Storage
    _a("onboard_storage", "Onboard storage", "Storage", "Onboard Storage", N,
       "Built-in storage capacity (eMMC/NVMe as shipped). Never added to memory.",
       unit="GB", applies=SYSTEMS, cols="storage_gb"),
    _a("drive_bays_2_5in", '2.5" drive bays', "Storage", '2.5" Drive Bays', I,
       'Number of 2.5" drive bays.', unit="bays", applies=SYSTEMS),
    # ------------------------------------------------------------- Performance
    _a("ai_perf_tops", "Max AI performance", "Performance",
       _base_super("Max AI Performance", " (TOPS)"), N,
       "Peak AI throughput in TOPS. Precision/sparsity is often unstated; see qualifiers. "
       "Do not compare with FP4 or FP32 TFLOPS.",
       unit="TOPS", family="ai_tops",
       cols={Mode.BASE: "ai_tops", Mode.SUPER: "ai_tops_super"}),
    _a("ai_perf_basis", "AI performance basis", "Performance", "AI Performance Basis", T,
       "Precision/sparsity basis of the TOPS figure as printed (e.g. 'INT8 TOPS (sparse, Base)').",
       family="ai_tops"),
    _a("fp4_tflops", "Max FP4 AI performance", "Performance",
       "Max FP4 AI Performance (TFLOPS)", N,
       "Peak FP4 throughput (Blackwell/Thor). Not comparable with INT8 TOPS.",
       unit="TFLOPS", family="fp4_tflops", applies=MODULES, cols="fp4_tflops"),
    _a("fp32_tflops", "Max FP32 performance", "Performance", _base_super("Max FP32 TFLOPS"), N,
       "Peak FP32 GPU throughput. The most widely available performance metric.",
       unit="TFLOPS", family="fp32_tflops",
       cols={Mode.BASE: "fp32_tflops", Mode.SUPER: "fp32_tflops_super"}),
    _a("fp16_tflops", "FP16 performance", "Performance", None, N,
       "FP16 throughput from the summary paragraph (older modules). Summary-derived.",
       unit="TFLOPS", family="fp16_tflops", aliases={"GFLOPS": 0.001, "TFLOPS": 1.0},
       applies=MODULES, cols="fp16_tflops"),
    # ------------------------------------------------------------------- Power
    _a("power_envelope", "Power envelope", "Power", _base_super("Power Envelope"), R,
       "Configurable module/kit power range. Not the same as system max power consumption.",
       unit="W", family="power_module", applies=MODULES,
       cols={Mode.BASE: "power_{bound}_w", Mode.SUPER: "power_super_{bound}_w"}),
    _a("power_input_voltage", "Power input voltage", "Power", "Power Input", R,
       "Accepted DC supply voltage range.", unit="V", family="power_input",
       applies=SYSTEMS, cols="input_v_{bound}"),
    _a("max_power_consumption", "Max power consumption", "Power", "Max Power Consumption", N,
       "Maximum whole-system power draw.", unit="W", family="power_system",
       applies=SYSTEMS, cols="max_power_w"),
    _a("poe_standard", "PoE standard", "Power", "PoE Standard", E,
       "IEEE PoE standard supported by the PoE ports.",
       allowed=["802.3af", "802.3at", "802.3bt"], applies=SYSTEMS, cols="poe_standard"),
    _a("poe_power_budget", "PoE total power budget", "Power", "PoE Total Power Budget (W)", N,
       "Total power available across all PoE ports.", unit="W", applies=SYSTEMS),
    # ----------------------------------------------------------------- Thermal
    _a("module_ttp_max", "Module max TTP temperature", "Thermal",
       "Module Max TTP Temperature", N,
       "Max thermal-transfer-plate temperature of a module. Not junction, not ambient.",
       unit="°C", family="temp_module_ttp", applies=MODULES, cols="module_ttp_max_c"),
    _a("module_tj_max", "Module max junction temperature", "Thermal",
       "Module Max Junction Temperature", N,
       "Max silicon junction temperature (Tj). Not an ambient operating temperature.",
       unit="°C", family="temp_module_junction", applies=MODULES, cols="module_tj_max_c"),
    _a("device_op_temp_max", "Max operating temperature", "Thermal",
       "Max Operating Temp (device)", N,
       "Upper bound of the finished device's ambient operating range.",
       unit="°C", family="temp_device_ambient", applies=SYSTEMS, cols="op_temp_max_c"),
    _a("device_op_temp_min", "Min operating temperature", "Thermal",
       "Min Operating Temp (device)", N,
       "Lower bound of the finished device's ambient operating range.",
       unit="°C", family="temp_device_ambient", applies=SYSTEMS, cols="op_temp_min_c"),
    _a("op_temp_conditions", "Operating temperature conditions", "Thermal",
       "Operating Temp Condition", L,
       "Caveats that apply to the operating temperature range.", applies=SYSTEMS),
    _a("cooling", "Cooling", "Thermal", "Cooling", E,
       "Cooling method as printed.", allowed=["Fanless", "Fan", "Fan/Fanless"],
       applies=SYSTEMS, cols="cooling"),
    # -------------------------------------------------------------- Mechanical
    _a("form_factor", "Form factor", "Mechanical", "Form Factor", F,
       "Module connector form factor: pin count, connector type, module size (mm).",
       unit="mm", applies=MODULES, cols="form_factor"),
    _a("dimensions", "Dimensions", "Mechanical", "Dimensions", D,
       "Overall dimensions in printed order. Axis order is not labelled in the source.",
       unit="mm", applies=SYSTEMS, cols="dimensions_mm"),
    _a("weight", "Weight", "Mechanical", "Weight", N, "Device weight.", unit="g",
       applies=SYSTEMS, cols="weight_g"),
    _a("ip_rating", "IP rating", "Mechanical", "IP Rating", E,
       "Ingress protection code (IEC 60529).", applies=SYSTEMS, cols="ip_rating"),
    _a("mounting", "Mounting", "Mechanical", "Mounting Type", L,
       "Supported mounting options.", applies=SYSTEMS, cols="mounting"),
    _a("shock_rating", "Shock rating", "Mechanical", "Shock Rating", T,
       "Shock test standard/conditions as printed.", applies=SYSTEMS),
    _a("vibration_rating", "Vibration rating", "Mechanical", "Vibration Rating", T,
       "Vibration test standard/conditions as printed.", applies=SYSTEMS),
    # ----------------------------------------------------------- Environmental
    _a("humidity_rating", "Humidity rating", "Environmental", "Humidity Rating", T,
       "Operating humidity as printed; %RH bounds in qualifiers when parseable.",
       unit="%RH", applies=SYSTEMS),
    # -------------------------------------------------------------- I/O flags
    *[
        _a(key, display, "I/O", label, B,
           f"{display} present (printed 'Yes'). A missing row means not stated, not absent.",
           applies=SYSTEMS)
        for key, display, label in [
            ("has_poe", "PoE support", "PoE"),
            ("has_hdmi", "HDMI output", "HDMI"),
            ("has_displayport", "DisplayPort output", "DisplayPort"),
            ("has_can", "CAN bus", "CAN Bus"),
            ("has_m2", "M.2 slot", "M.2 Slot"),
            ("has_mpcie", "Mini-PCIe slot", "mPCIe"),
            ("has_sim", "SIM slot", "SIM Slot"),
            ("has_sd_card", "SD/TF card slot", "SD/TF Card"),
            ("has_dio", "Digital I/O", "Digital IO"),
            ("has_serial", "Serial COM", "Serial COM"),
        ]
    ],
    # ------------------------------------------------------------- I/O counts
    *[
        _a(key, display, "I/O", label, I, desc, unit=unit, applies=SYSTEMS, cols=col)
        for key, display, label, unit, col, desc in [
            ("usb_ports", "USB ports", "USB Ports", "ports", "usb_ports",
             "Total USB ports (all types)."),
            ("ethernet_ports", "Ethernet ports", "Ethernet Ports", "ports", "ethernet_ports",
             "Number of Ethernet ports."),
            ("poe_ports", "PoE ports", "PoE Port Count", "ports", "poe_ports",
             "Number of PoE-capable Ethernet ports. Independent of the PoE flag."),
            ("can_ports", "CAN ports", "CAN Port Count", "ports", "can_ports",
             "Number of CAN bus ports."),
            ("serial_ports", "Serial ports", "Serial Port Count", "ports", "serial_ports",
             "Number of serial (RS-232/422/485) ports."),
            ("m2_slots", "M.2 slots", "M.2 Slot Count", "slots", "m2_slots",
             "Number of M.2 slots."),
            ("mpcie_slots", "Mini-PCIe slots", "Mini-PCIe Slot Count", "slots", None,
             "Number of Mini-PCIe slots."),
            ("dio_channels_total", "Digital I/O channels", "Digital I/O Channels (Total)",
             "channels", None, "Total digital I/O channels."),
            ("di_channels", "Digital input channels", "Digital Input Channels", "channels",
             None, "Digital input channels."),
            ("do_channels", "Digital output channels", "Digital Output Channels", "channels",
             None, "Digital output channels."),
            ("camera_inputs_mipi", "MIPI CSI camera inputs", "MIPI Camera Inputs", "inputs",
             "camera_inputs_mipi", "Number of MIPI CSI-2 camera inputs."),
            ("camera_inputs_gmsl", "GMSL camera inputs", "GMSL Camera Inputs", "inputs",
             "camera_inputs_gmsl", "Number of GMSL camera inputs."),
            ("sfp_qsfp_ports", "SFP/QSFP ports", "SFP/QSFP Ports", "ports", None,
             "Number of SFP/QSFP cages."),
            ("pcie_max_gen", "PCIe max generation", "PCIe Max Generation", "gen", None,
             "Highest PCIe generation supported."),
        ]
    ],
    _a("max_ethernet_speed", "Max Ethernet speed", "I/O", "Max Ethernet Speed", N,
       "Fastest Ethernet port speed.", unit="Gbps", cols="max_ethernet_gbps"),
    _a("m2_slot_specs", "M.2 slots (key / size)", "I/O", "M.2 Slots (Key / Size)", L,
       "M.2 slot keys and sizes as printed.", applies=SYSTEMS),
    # ------------------------------------------------------------ Connectivity
    _a("has_wifi_bt", "Wi-Fi / Bluetooth", "Connectivity", "WiFi/Bluetooth", B,
       "Wi-Fi/Bluetooth supported (printed 'Yes'). Missing means not stated.", applies=SYSTEMS),
    _a("cellular", "Cellular", "Connectivity", "Cellular", E,
       "Cellular generation supported (typically via module slot).",
       allowed=["4G/LTE", "5G"], applies=SYSTEMS, cols="cellular"),
    # -------------------------------------------- Software / ecosystem / other
    _a("sdk_support", "SDK support", "Software", "SDK Support", T,
       "Supported NVIDIA software stack version as printed.", applies=SYSTEMS,
       cols="sdk_support"),
    _a("partner_programs", "Partner programs", "Ecosystem", "Partner Programs", L,
       "NVIDIA partner programs the manufacturer belongs to.", applies=SYSTEMS),
    _a("marketplace_listings", "Marketplace listings", "Ecosystem", "Marketplace Listings", L,
       "Marketplaces where the product is listed.", applies=SYSTEMS),
    _a("certifications", "Certifications", "Compliance", "Certifications", L,
       "Compliance certifications and test standards as printed.", applies=SYSTEMS,
       cols="certifications"),
    _a("application_domains", "Application domains", "Application", "Application Domains", L,
       "Target application domains stated by the manufacturer.", applies=SYSTEMS),
    # -------------------------------------------------- Summary-only attributes
    _a("lifecycle_until", "Lifecycle commitment until", "Identity", None, I,
       "Year until which availability is committed (summary-derived). Not a status.",
       unit="year", cols="lifecycle_until"),
    _a("part_numbers_mentioned", "Part numbers mentioned", "Identity", None, L,
       "Part numbers mentioned in the summary. May include related SKUs, not only this product."),
    _a("list_price_usd", "List price", "Commercial", None, N,
       "Price mentioned in the summary (summary-derived; may be outdated).", unit="USD"),
]


REGISTRY: dict[str, AttributeDefinition] = {}
_LABEL_INDEX: dict[str, tuple[AttributeDefinition, Mode]] = {}


def _norm_label(label: str) -> str:
    return " ".join(label.split()).casefold()


def _build() -> None:
    for d in _DEFINITIONS:
        if d.key in REGISTRY:
            raise ValueError(f"duplicate attribute key: {d.key}")
        REGISTRY[d.key] = d
        for label, mode in d.raw_labels.items():
            norm = _norm_label(label)
            if norm in _LABEL_INDEX:
                raise ValueError(f"label mapped twice: {label!r}")
            _LABEL_INDEX[norm] = (d, mode)
    seen: dict[str, str] = {}
    for d in _DEFINITIONS:
        for col in d.product_columns.values():
            for c in ([col.format(bound="min"), col.format(bound="max")]
                      if "{bound}" in col else [col]):
                if c in seen:
                    raise ValueError(f"wide column {c!r} fed by {seen[c]} and {d.key}")
                seen[c] = d.key


_build()


@dataclass(frozen=True)
class ResolvedLabel:
    definition: AttributeDefinition | None  # None -> unknown label
    mode: Mode
    label_unit: str | None                  # unit declared in the label, e.g. "GB/s"


def label_unit(label: str) -> str | None:
    m = _LABEL_UNIT_RE.search(label)
    return m.group(1) if m else None


def resolve_label(raw_label: str) -> ResolvedLabel:
    """Map a raw table label to (definition, mode, label unit).

    1. Exact (whitespace/case-normalised) match against registered labels.
    2. Fallback: strip a ', Super mode' marker and retry, so an unseen Super
       variant of a known label still resolves (mode=super).
    3. Otherwise the definition is None and the caller keeps the row as unmapped.
    """
    unit = label_unit(raw_label)
    hit = _LABEL_INDEX.get(_norm_label(raw_label))
    if hit:
        return ResolvedLabel(hit[0], hit[1], unit)
    if SUPER_SUFFIX.casefold() in raw_label.casefold():
        stripped = re.sub(re.escape(SUPER_SUFFIX), "", raw_label, flags=re.IGNORECASE)
        hit = _LABEL_INDEX.get(_norm_label(stripped))
        if hit:
            return ResolvedLabel(hit[0], Mode.SUPER, unit)
    mode = Mode.SUPER if SUPER_SUFFIX.casefold() in raw_label.casefold() else Mode.BASE
    return ResolvedLabel(None, mode, unit)


def unmapped_key(raw_label: str) -> str:
    """Deterministic key for an unknown label: 'unmapped__<slug>'."""
    slug = re.sub(r"[^a-z0-9]+", "_", raw_label.casefold()).strip("_") or "label"
    return f"unmapped__{slug}"


def table_labels() -> list[str]:
    """All registered raw table labels (77 for the current datasheet vocabulary)."""
    return [label for d in _DEFINITIONS for label in d.raw_labels]
