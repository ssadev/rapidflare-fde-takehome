# Normalization Rules

Deterministic rules that turn a raw table row `(Spec type, Attribute, Value)` into a typed
`ProductSpecification`. They are implemented in `ingestion/normalizer.py` and driven by
`ingestion/attribute_registry.py`.

## 1. Global rules

| # | Rule |
|---|---|
| G1 | `value_raw` and `attribute_raw` are stored exactly as printed. Wrapped lines inside a cell are joined with one space, and that is the only change. |
| G2 | Text cleanup before parsing only: NBSP → space, collapse whitespace, trim. Unicode signs are kept in `value_raw`. |
| G3 | **Label → (key, mode).** Strip a trailing `", Super mode"` (before an optional `(unit)`) → `mode=super`, else `mode=base`. The remaining label is looked up in the registry. |
| G4 | **Label unit.** A trailing `(GB/s)`, `(TOPS)`, `(TFLOPS)`, `(W)` in the label declares the unit. If the value also carries a unit and they disagree → `UNIT_MISMATCH` warning. The value unit is kept, and nothing is converted silently. |
| G5 | **Thousands separators.** A comma is removed only if the token matches `^\d{1,3}(,\d{3})+(\.\d+)?$` (`1,792`, `2,700`). Any other comma is a list separator. |
| G6 | **Integers stay integers.** `"64"` → `64` (int); `"204.8"` → `204.8` (float). |
| G7 | **Ranges.** `^(-?\d+(?:\.\d+)?)\s*[–—-]\s*(-?\d+(?:\.\d+)?)\s*(unit)?$`. En dash, em dash and hyphen are accepted. `min > max` → `VALUE_PARSE_FAILED`. |
| G8 | **Negative numbers.** A leading `-`/`−` directly before a digit and after whitespace or the start of the string is a sign, not a range separator (`"-25 °C"`). |
| G9 | **Booleans.** `"Yes"` → `True`. `"No"` → `False` (supported but not seen). Anything else → `VALUE_PARSE_FAILED`, raw kept. **A missing boolean row is never `False`.** |
| G10 | **Lists.** Split on `,` (after G5), trim, drop empties, keep order and case. |
| G11 | **Enums.** Whitespace-normalised and compared case-sensitively with `allowed_values`. A value not in the list is kept, with an `UNEXPECTED_ENUM_VALUE` warning. |
| G12 | **No cross-attribute fill.** No rule ever writes a value into a different key, a different mode or a different product. |
| G13 | **Unit conversion only through the registry `unit_aliases`.** When applied, the original unit goes into `qualifiers["converted_from"]`. Used only for summary FP16 GFLOPS → TFLOPS. |

## 2. Comparability families (guarding against false comparisons)

Values compare directly only inside the same `metric_family`. The query engine and agent
refuse, or explicitly caveat, comparisons across families.

| metric_family | Keys | Notes |
|---|---|---|
| `ai_tops` | `ai_perf_tops` (base, super) | Precision/sparsity come from `ai_perf_basis` or summary corroboration. If the basis is unknown on either side, the comparison is caveated. |
| `fp4_tflops` | `fp4_tflops` | Thor-class only. **Never compared with `ai_tops`.** |
| `fp32_tflops` | `fp32_tflops` (base, super) | The only performance metric present on 15/20 products, so it is the safest cross-generation compare. |
| `fp16_tflops` | `fp16_tflops` (summary-only) | Jetson Nano, TX2. |
| `temp_module_ttp` | `module_ttp_max` | Thermal Transfer Plate limit. |
| `temp_module_junction` | `module_tj_max` | Silicon junction (Tj) limit. |
| `temp_device_ambient` | `device_op_temp_min`, `device_op_temp_max` | Whole-device operating range. |
| `power_module` | `power_envelope` (base, super) | Module/kit TDP envelope. |
| `power_system` | `max_power_consumption` | Whole-system draw. Not the same as the envelope. |
| `power_input` | `power_input_voltage` | Supply voltage range, in V. |

## 3. Special topics

### Memory capacity and bandwidth
- `Memory` → `memory_capacity`, unit GB. For modules it means module DRAM, and for partner
  systems it means system RAM (printed the same way). `applies_to` documents this. We do
  not split the key, because the source does not tell them apart and splitting would mean guessing.
- `Memory Bandwidth (GB/s)` → `memory_bandwidth` (base); `…, Super mode (GB/s)` → same key,
  `mode=super`. The Orin NX 16GB prints 102 for both; both rows are kept.
- `Onboard Storage` (GB) is a separate key from memory and is never added to it.

### AI performance: TOPS, FP4, FP32, sparse vs dense, base vs Super
- `Max AI Performance (TOPS)` → `ai_perf_tops`, base. `…, Super mode (TOPS)` → `ai_perf_tops`, super.
- `AI Performance Basis` → `ai_perf_basis` (text), parsed into qualifiers:
  `precision` ∈ {INT8, FP8, FP4, FP16, …} from the leading token; `sparsity` ∈ {sparse, dense}
  if printed; `basis_mode` = `Base`/`Super` if printed. Example:
  `"INT8 TOPS (sparse, Base)"` → precision=INT8, sparsity=sparse, basis_mode=Base.
- **Attaching the basis to TOPS values.** In the same product, the basis qualifiers are copied
  onto the `ai_perf_tops` row whose mode matches `basis_mode` (default base), marked
  `qualifiers["basis_source"]="table"`.
- **Summary corroboration (rule S03).** A summary claim like `"up to 157 INT8 TOPS (Super mode)"`
  whose number equals a table TOPS value adds `precision`/`sparsity` qualifiers with
  `basis_source="summary"`. If the number matches no table value → `SUMMARY_TABLE_CONFLICT`.
- **The basis is never inferred from the product family.** Thor `1,035 TOPS` next to
  `2,070 FP4 TFLOPS` has no stated basis, so `ai_tops_basis` stays empty.
- `Max FP4 AI Performance (TFLOPS)` → `fp4_tflops` (its own family).
  `Max FP32 TFLOPS` (+ Super) → `fp32_tflops`.

### Base vs Super modes
- Mode is a column, not part of the key. Products sheet: `*_super` columns are filled only from
  `mode=super` rows.
- Validation: `super >= base` for TOPS, FP32 and bandwidth (`SUPER_BELOW_BASE` warning otherwise);
  a Super power range must have `max >= base max`.

### Power ranges
- `Power Envelope` → `power_envelope` range W → `power_min_w`/`power_max_w`.
- `Power Input` → `power_input_voltage` range V.
- `Max Power Consumption` (W) and `PoE Total Power Budget (W)` are separate numeric keys. They are
  never merged with the envelope.

### Temperatures (three distinct concepts)
| Raw label | Key | Meaning |
|---|---|---|
| Module Max TTP Temperature | `module_ttp_max` | Max thermal-transfer-plate temperature of a module |
| Module Max Junction Temperature | `module_tj_max` | Max silicon junction temperature |
| Max / Min Operating Temp (device) | `device_op_temp_max` / `_min` | Ambient operating range of a finished device |
| Operating Temp Condition | `op_temp_conditions` (list) | Caveats like "Depends on power mode" |

`Products.op_temp_min_c/max_c` are fed **only** by the device keys. A module with only a TTP or
Tj value has empty operating-temperature cells. Validation: `min < max`.

### Core counts
`CPU Cores`, `GPU CUDA Cores`, `Tensor Cores`, `NVDLA Engines` → integers (G5/G6).
An explicit `0` (Nano, TX2) is stored. A missing row (Thor-class has no Tensor/NVDLA rows) stays missing.
CPU core *type* comes only from the summary (rule S07) and is stored as `cpu_type` text.

### Ethernet and PoE
- `Ethernet Ports`, `PoE Port Count` → integers. `Max Ethernet Speed` `"1GbE"`/`"25GbE"` →
  number, unit `Gbps` (`^(\d+(?:\.\d+)?)\s*G(?:b)?E$`).
- `PoE` (Yes) → `has_poe` boolean. It is **independent** of `PoE Port Count`: AI Blox prints
  PoE=Yes with no count, so `poe_ports` stays empty, not 1.
- `PoE Standard` → enum {802.3af, 802.3at, 802.3bt}.

### Dimensions and form factor
- `Dimensions` `"a × b × c mm"` → `value_parts=[a,b,c]` in printed order, unit mm; `×` or `x`
  accepted. The order is not labelled in the sources, so it is not mapped to L/W/H.
- `Form Factor` `"699-pin B2B (100x87mm)"` → `qualifiers{pins=699, connector=B2B}`,
  `value_parts=[100, 87]`, unit mm. Pattern `^(\d+)-pin\s+(.+?)\s*\(([\d.]+)x([\d.]+)mm\)$`.
  When a dev kit prints a module form factor (IGX Thor DK Mini), it is stored as printed, with an
  info issue `FORM_FACTOR_ON_NON_MODULE`.

### Lifecycle
- Table `Lifecycle Status` ∈ {Active, EOL} → `lifecycle_status`.
- Summary rule S01 `(\d+)-year lifecycle \(until (\d{4})\)` → `lifecycle_until` (int year),
  qualifier `commitment_years`. It does **not** set `lifecycle_status` (a commitment is not a status).
- No row → `Lifecycle.NOT_STATED`. Never defaulted to Active.

## 4. Attribute registry: all 77 table labels

Type codes: I integer · N number · R range · B boolean · E enum · L list · T text ·
D dimensions · F form factor. "Wide" = Products column (base mode unless noted).

| # | Spec type | Raw label | Key | Mode | Type | Unit | Wide column |
|---|---|---|---|---|---|---|---|
| 1 | Identity | Device Type | `device_type` | base | E | — | `device_type`, `category` |
| 2 | Identity | Manufacturer | `manufacturer` | base | T | — | `manufacturer` |
| 3 | Identity | Product Line | `product_line` | base | T | — | `product_line` |
| 4 | Identity | Lifecycle Status | `lifecycle_status` | base | E | — | `lifecycle_status` |
| 5 | Compatibility | Compute Platforms | `compute_platform` | base | E | — | `compute_platform` |
| 6 | Compatibility | Compute Module Families | `compute_module_family` | base | T | — | `module_family` |
| 7 | Compatibility | Compute Modules | `compute_module` | base | T | — | `compute_module` (+ link) |
| 8 | Compute | CPU Cores | `cpu_cores` | base | I | cores | `cpu_cores` |
| 9 | Compute | GPU CUDA Cores | `gpu_cuda_cores` | base | I | cores | `cuda_cores` |
| 10 | Compute | Tensor Cores | `gpu_tensor_cores` | base | I | cores | `tensor_cores` |
| 11 | Compute | NVDLA Engines | `nvdla_engines` | base | I | engines | `nvdla_engines` |
| 12 | Compute | GPU Architecture | `gpu_architecture` | base | E | — | `gpu_architecture` |
| 13 | Memory | Memory | `memory_capacity` | base | N | GB | `memory_gb` |
| 14 | Memory | Memory Type | `memory_type` | base | E | — | `memory_type` |
| 15 | Memory | Memory Bandwidth (GB/s) | `memory_bandwidth` | base | N | GB/s | `memory_bw_gbps` |
| 16 | Memory | Memory Bandwidth, Super mode (GB/s) | `memory_bandwidth` | super | N | GB/s | `memory_bw_super_gbps` |
| 17 | Storage | Onboard Storage | `onboard_storage` | base | N | GB | `storage_gb` |
| 18 | Storage | 2.5" Drive Bays | `drive_bays_2_5in` | base | I | bays | — |
| 19 | Performance | Max AI Performance (TOPS) | `ai_perf_tops` | base | N | TOPS | `ai_tops` |
| 20 | Performance | Max AI Performance, Super mode (TOPS) | `ai_perf_tops` | super | N | TOPS | `ai_tops_super` |
| 21 | Performance | AI Performance Basis | `ai_perf_basis` | base | T | — | `ai_tops_basis` |
| 22 | Performance | Max FP4 AI Performance (TFLOPS) | `fp4_tflops` | base | N | TFLOPS | `fp4_tflops` |
| 23 | Performance | Max FP32 TFLOPS | `fp32_tflops` | base | N | TFLOPS | `fp32_tflops` |
| 24 | Performance | Max FP32 TFLOPS, Super mode | `fp32_tflops` | super | N | TFLOPS | `fp32_tflops_super` |
| 25 | Power | Power Envelope | `power_envelope` | base | R | W | `power_min_w`, `power_max_w` |
| 26 | Power | Power Envelope, Super mode | `power_envelope` | super | R | W | `power_super_min_w`, `power_super_max_w` |
| 27 | Power | Power Input | `power_input_voltage` | base | R | V | `input_v_min`, `input_v_max` |
| 28 | Power | Max Power Consumption | `max_power_consumption` | base | N | W | `max_power_w` |
| 29 | Power | PoE Standard | `poe_standard` | base | E | — | `poe_standard` |
| 30 | Power | PoE Total Power Budget (W) | `poe_power_budget` | base | N | W | — |
| 31 | Thermal | Module Max TTP Temperature | `module_ttp_max` | base | N | °C | `module_ttp_max_c` |
| 32 | Thermal | Module Max Junction Temperature | `module_tj_max` | base | N | °C | `module_tj_max_c` |
| 33 | Thermal | Max Operating Temp (device) | `device_op_temp_max` | base | N | °C | `op_temp_max_c` |
| 34 | Thermal | Min Operating Temp (device) | `device_op_temp_min` | base | N | °C | `op_temp_min_c` |
| 35 | Thermal | Operating Temp Condition | `op_temp_conditions` | base | L | — | — |
| 36 | Thermal | Cooling | `cooling` | base | E | — | `cooling` |
| 37 | Mechanical | Form Factor | `form_factor` | base | F | mm | `form_factor` (raw) |
| 38 | Mechanical | Dimensions | `dimensions` | base | D | mm | `dimensions_mm` (raw) |
| 39 | Mechanical | Weight | `weight` | base | N | g | `weight_g` |
| 40 | Mechanical | IP Rating | `ip_rating` | base | E | — | `ip_rating` |
| 41 | Mechanical | Mounting Type | `mounting` | base | L | — | `mounting` |
| 42 | Mechanical | Shock Rating | `shock_rating` | base | T | — | — |
| 43 | Mechanical | Vibration Rating | `vibration_rating` | base | T | — | — |
| 44 | Environmental | Humidity Rating | `humidity_rating` | base | T (+R %RH if parseable) | %RH | — |
| 45 | I/O | PoE | `has_poe` | base | B | — | — |
| 46 | I/O | HDMI | `has_hdmi` | base | B | — | — |
| 47 | I/O | DisplayPort | `has_displayport` | base | B | — | — |
| 48 | I/O | CAN Bus | `has_can` | base | B | — | — |
| 49 | I/O | M.2 Slot | `has_m2` | base | B | — | — |
| 50 | I/O | mPCIe | `has_mpcie` | base | B | — | — |
| 51 | I/O | SIM Slot | `has_sim` | base | B | — | — |
| 52 | I/O | SD/TF Card | `has_sd_card` | base | B | — | — |
| 53 | I/O | Digital IO | `has_dio` | base | B | — | — |
| 54 | I/O | Serial COM | `has_serial` | base | B | — | — |
| 55 | I/O | USB Ports | `usb_ports` | base | I | ports | `usb_ports` |
| 56 | I/O | Ethernet Ports | `ethernet_ports` | base | I | ports | `ethernet_ports` |
| 57 | I/O | PoE Port Count | `poe_ports` | base | I | ports | `poe_ports` |
| 58 | I/O | CAN Port Count | `can_ports` | base | I | ports | `can_ports` |
| 59 | I/O | Serial Port Count | `serial_ports` | base | I | ports | `serial_ports` |
| 60 | I/O | M.2 Slot Count | `m2_slots` | base | I | slots | `m2_slots` |
| 61 | I/O | Mini-PCIe Slot Count | `mpcie_slots` | base | I | slots | — |
| 62 | I/O | Digital I/O Channels (Total) | `dio_channels_total` | base | I | channels | — |
| 63 | I/O | Digital Input Channels | `di_channels` | base | I | channels | — |
| 64 | I/O | Digital Output Channels | `do_channels` | base | I | channels | — |
| 65 | I/O | MIPI Camera Inputs | `camera_inputs_mipi` | base | I | inputs | `camera_inputs_mipi` |
| 66 | I/O | GMSL Camera Inputs | `camera_inputs_gmsl` | base | I | inputs | `camera_inputs_gmsl` |
| 67 | I/O | SFP/QSFP Ports | `sfp_qsfp_ports` | base | I | ports | — |
| 68 | I/O | PCIe Max Generation | `pcie_max_gen` | base | I | gen | — |
| 69 | I/O | Max Ethernet Speed | `max_ethernet_speed` | base | N | Gbps | `max_ethernet_gbps` |
| 70 | I/O | M.2 Slots (Key / Size) | `m2_slot_specs` | base | L | — | — |
| 71 | Connectivity | WiFi/Bluetooth | `has_wifi_bt` | base | B | — | — |
| 72 | Connectivity | Cellular | `cellular` | base | E | — | `cellular` |
| 73 | Software | SDK Support | `sdk_support` | base | T (+ `jetpack_version` qualifier) | — | `sdk_support` |
| 74 | Ecosystem | Partner Programs | `partner_programs` | base | L | — | — |
| 75 | Ecosystem | Marketplace Listings | `marketplace_listings` | base | L | — | — |
| 76 | Compliance | Certifications | `certifications` | base | L | — | `certifications` |
| 77 | Application | Application Domains | `application_domains` | base | L | — | — |

77 raw labels map to **73 keys**: the 4 Super-mode labels (#16, #20, #24, #26) share a key
with their base label and differ only in `mode`.
Enum `allowed_values` start from the values observed (e.g. `gpu_architecture` ∈ {Maxwell, Pascal,
Volta, Ampere, Blackwell}).

## 5. Summary-derived attributes (regex rules)

The summary paragraph is always stored verbatim (`Products.summary`, and `Sources`). These rules
extract a small set of extra values. All rows get `source_region=summary`,
`method=regex:Sxx`, and `page` = the page where the summary sits.

| Rule | Pattern (simplified) | Output | Example source |
|---|---|---|---|
| S01 | `(\d+)-year lifecycle \(until (\d{4})\)` | `lifecycle_until` (I) | IGX Orin 700 → 2033 |
| S02 | `P/N ([\d-]{10,})` | `part_numbers_mentioned` (L) | IGX T5000 → 2 numbers. Stored as "mentioned" because one belongs to Jetson T5000 |
| S03 | `([\d,.]+)\s+(INT8\|FP4\|FP8\|FP16)\s+(TOPS\|TFLOPS)(?:\s*\(([^)]*)\))?` | **claim** → basis qualifiers / conflict check | "157 INT8 TOPS (Super mode)", "2070 FP4 TFLOPS (sparse)" |
| S04 | `([\d.]+)\s+(GFLOPS\|TFLOPS)\s+FP16` | `fp16_tflops` (N, GFLOPS→TFLOPS ×0.001) | Nano "472 GFLOPS FP16" → 0.472; TX2 1.33 |
| S05 | `([\d.]+)[–-]([\d.]+)\s*W\b` | **claim** vs `power_envelope` (base or super) | "15–40W", "40-130 W" |
| S06 | `(\d+)\s*GB\s+LPDDR\w+` / `\(([\d.]+) GB/s\)` | **claims** vs memory / bandwidth | "8GB LPDDR5 (102 GB/s)" matches Super bandwidth |
| S07 | `\b((?:dual-\w+\s*\+\s*)?\d+-core\s+[\w-]+)\b(?!\s+GPU)` | `cpu_type` (T) | "8-core Cortex-A78AE", "dual-Denver + 4-core Cortex-A57". The `\b` + lookahead reject "2560-core Blackwell GPU" (IGX T5000). Without the second `\b`, backtracking let "2560-core Blackwel" through (found while implementing) |
| S08 | `(\d+)\s+CUDA\s*\+\s*(\d+)\s+Tensor` | **claims** vs core counts | "1024 CUDA + 32 Tensor cores" |
| S09 | `\$(\d[\d,]*(?:\.\d{2})?)` | `list_price_usd` (N) + info issue "price may be outdated" | Orin Nano Super DK → 249 |
| S10 | `(-?\d+)\s*(?:to\|~)\s*\+?(-?\d+)\s*°?C` | **claim** vs device operating temperature | Aetina "-25 to +80 °C", Seeed "-20~60C" |
| S11 | `(\d+)[–-](\d+)\s*V(?:DC)?\b` | **claim** vs `power_input_voltage` | "12-24 VDC", "9-50V" |

How a **claim** is resolved (`summary_extractor.resolve_claims`):

- **Match:** the claim's number(s) equal a table value for the same key in *any* mode (base, then
  super), and the matched mode is recorded. If the claim names a mode (e.g. "(Super mode)"),
  only that mode can match. No new row is written. An S03 match adds `precision`/`sparsity`
  qualifiers (`basis_source=summary`) to the matched TOPS/FP4 row unless the table's AI Performance
  Basis already states them. A disagreement there → `BASIS_CONFLICT` (warning), and the table qualifier is kept.
- **Conflict:** the key exists in the table but no mode matches → `SUMMARY_TABLE_CONFLICT`
  (warning) with the summary text, summary value and every table value. The table value is never
  modified. The summary value is kept as its own `source_region=summary` row carrying the
  `SUMMARY_TABLE_CONFLICT` warning, so both values and their provenance survive.
- **Summary-only:** no table value for that key → `SUMMARY_ONLY_FACT` (info), and a summary row is written.

Multi-target claims (S10 min+max) must match **all** targets in the same mode.
Table basis (`AI Performance Basis` row) is attached to the TOPS row of the mode it names
(`basis_source=table`). Without a target row → `BASIS_TARGET_MISSING` (info).

**Implemented results (all 20 datasheets):** 466 table specs + 14 summary specs = 480; 58 claims,
all matched (0 conflicts). Super-mode matches: Orin Nano 8GB (TOPS, power, bandwidth) and Orin NX 16GB
(TOPS, power).

**Probe results (Phase 2, all 20 summaries):** every claim from S03/S05/S06/S08/S10/S11 matches a
table value in some mode, so the expected `SUMMARY_TABLE_CONFLICT` count is **0**. Orin Nano 8GB
"102 GB/s" and "7–25W" match the *Super* rows, and the matched mode is recorded. Known gaps
the rules do not catch: Seeed "2x RJ45 (PoE opt)" vs `PoE Port Count = 1`; IGX Orin 700
"up to 125 W without dGPU" (single value with a qualifier, not a range); Aetina "117 TOPS" (no
precision printed). These stay in the verbatim summary.

Deliberately **not** extracted (left in the verbatim summary for the agent to quote): feature
keywords such as "ECC", "functional safety", "dGPU support", "Wi-Fi 6E", "ConnectX-7". Negation
("**no** dGPU support") makes keyword flags unreliable without real parsing.
