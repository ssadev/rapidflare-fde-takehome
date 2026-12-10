# Catalog Schema

Output: `data/output/product_catalog.xlsx`, one workbook with six sheets.

| Sheet | Grain | Role |
|---|---|---|
| `Products` | 1 row per product (20), 67 columns | **Generated view** for filtering and comparing. Curated, typed columns. |
| `Specifications` | 1 row per product × attribute × mode | **Source of truth.** Raw value, normalised value, unit, file, page. |
| `Attributes` | 1 row per attribute key | Dictionary: meaning, type, unit, comparability family, coverage. |
| `Sources` | 1 row per input PDF | Checksum, metadata, extraction status. Failed PDFs still appear here. |
| `Issues` | 1 row per finding | Warnings, conflicts, derived fields, parse failures. |
| `README` | static | How to read the workbook, run metadata. |

## Why this shape

- The brief asks for *one row per product with exact values to filter and compare* **and**
  *the source (datasheet + page) of every value*. A wide sheet can't hold per-value provenance
  without doubling its columns. A long sheet is awkward for a person scanning in Excel. So:
  the long table is the truth, and the wide table is a deterministic projection of it.
- The 20 products share only ~15 attributes. Partner systems add ~50 I/O, mechanical and
  compliance attributes that modules never have. A wide sheet with all 77 columns would be
  ~70% empty. `Products` therefore carries a curated subset, and `Specifications` carries everything.
- `Attributes` lets the agent (and a reviewer) see what a column *means*. This matters most
  where similar-sounding fields differ (TTP vs junction vs ambient temperature).

## Conventions (all sheets)

- **Empty cell = not stated in the datasheet.** Never `0`, never `No`, never `N/A`.
- **Explicit zero is kept** (e.g. Jetson Nano `tensor_cores = 0`).
- Integers are written as Excel integers (no `1792.0`). Decimals are kept as printed (no rounding).
- Lists are joined with `"; "` in cells (commas appear *inside* values such as
  `"MIL-STD-810G, Method 516.7"`).
- Units are in column names on `Products` (`memory_gb`, `power_max_w`) and in a `unit`
  column on `Specifications`.
- `product_id` = slug of the PDF filename stem without `_datasheet`
  (e.g. `nvidia-jetson-agx-orin-64gb`). It is stable, unique and readable.

---

## Sheet: `Specifications` (authoritative)

| Column | Type | Example | Notes |
|---|---|---|---|
| `product_id` | str | `nvidia-jetson-orin-nx-16gb` | FK → Products |
| `attribute_key` | str | `ai_perf_tops` | FK → Attributes; `unmapped__<slug>` if label unknown |
| `mode` | enum | `base` / `super` | From the `", Super mode"` label suffix; default `base` |
| `spec_group` | str | `Performance` | Raw "Spec type" column, verbatim |
| `attribute_raw` | str | `Max AI Performance, Super mode (TOPS)` | Raw label; wrapped lines joined with one space |
| `value_raw` | str | `157 TOPS` | Exact PDF text (wraps joined), never edited |
| `value_type` | enum | `number` | integer · number · range · boolean · enum · list · text · dimensions · form_factor |
| `value_num` | int/float | `157` | integer/number types |
| `value_min` | float | `10` | range types (also humidity %RH ranges) |
| `value_max` | float | `40` | range types |
| `value_bool` | bool | `TRUE` | boolean types |
| `value_text` | str | `LPDDR5X` | enum/text, whitespace-normalised |
| `value_list` | str | `CE; FCC Class A; UKCA` | list types |
| `value_parts` | str | `243.19; 112.4; 56.88` | dimensions / form-factor size, in printed order |
| `unit` | str | `TOPS` | Canonical unit (see normalization_rules.md) |
| `qualifiers` | str | `precision=INT8; sparsity=sparse` | Key=value context (basis, pins, connector, conversion note) |
| `source_file` | str | `NVIDIA_Jetson_Orin_NX_16GB_datasheet.pdf` | |
| `page` | int | `1` | 1-based |
| `source_region` | enum | `table` | table · summary · title · pdf_metadata · filename · derived |
| `table_row` | int | `17` | 1-based data-row index within that page's table (header excluded); empty for non-table |
| `method` | str | `pdfplumber.table` / `regex:S03` | Exactly which code path produced the value |
| `warnings` | str | `UNIT_MISMATCH` | Issue codes attached to this row |

Primary key: (`product_id`, `attribute_key`, `mode`, `source_region`). A table value and a
summary-derived value for the same attribute can coexist; `Products` always prefers `table`.

## Sheet: `Products` (generated, 67 columns)

Built only from `Specifications` + identity resolution. Each populated metric cell has an
Excel comment `"<file> p.<page> (<region>)"`. Column groups:

| Group | Columns |
|---|---|
| Identity | `product_id`, `display_name`, `product_name`, `manufacturer`, `category`, `device_type`, `product_line`, `compute_platform`, `module_family`, `compute_module`, `compute_module_product_id`, `module_relationship`, `module_family_candidates`, `lifecycle_status`, `lifecycle_until` |
| Compute | `gpu_architecture`, `cuda_cores`, `tensor_cores`, `nvdla_engines`, `cpu_cores`, `cpu_type` |
| Memory / storage | `memory_gb`, `memory_type`, `memory_bw_gbps`, `memory_bw_super_gbps`, `storage_gb` |
| AI performance | `ai_tops`, `ai_tops_super`, `ai_tops_basis`, `fp4_tflops`, `fp32_tflops`, `fp32_tflops_super`, `fp16_tflops` |
| Power | `power_min_w`, `power_max_w`, `power_super_min_w`, `power_super_max_w`, `input_v_min`, `input_v_max`, `max_power_w` |
| Thermal | `op_temp_min_c`, `op_temp_max_c`, `module_ttp_max_c`, `module_tj_max_c`, `cooling` |
| I/O | `ethernet_ports`, `max_ethernet_gbps`, `poe_ports`, `poe_standard`, `usb_ports`, `can_ports`, `serial_ports`, `camera_inputs_mipi`, `camera_inputs_gmsl`, `m2_slots` |
| Mechanical / compliance | `form_factor`, `dimensions_mm`, `weight_g`, `ip_rating`, `mounting`, `certifications`, `sdk_support`, `cellular` |
| Source | `source_file`, `pages`, `summary` (verbatim), `issue_count` |

This is 67 columns, more than the ~30 first approved. The extra ones are I/O, thermal and module-relationship
columns (PoE ports, operating temperature, camera inputs, `module_relationship`) that customer questions
about partner systems need. Everything else (shock, vibration, humidity, M.2 key layout, booleans
such as `has_hdmi`) is only in `Specifications`. `issue_count` counts error + warning issues
for the product. `ai_tops_basis` shows precision/sparsity only where stated (e.g. `INT8 sparse`,
`super: INT8`). Header cells carry a comment with the column's meaning and unit.

Pivot rules (`products_view.py`):

1. Each wide column is fed by exactly **one** (`attribute_key`, `mode`) pair, declared in the registry.
2. No fill-down: `ai_tops_super` stays empty for products without a Super row; base values
   are never copied into Super columns.
3. Ranges fan out to `_min` / `_max` columns. Lists are joined with `"; "`.
4. If both a `table` and a `summary` row exist for the same key+mode, the table wins and
   the conflict, if any, is already in `Issues`.
5. Identity columns may come from `pdf_metadata` / `filename` / `derived`. The
   `Issues` sheet records which (`MANUFACTURER_DERIVED`, `CATEGORY_DERIVED`).

## Sheet: `Attributes`

| Column | Example |
|---|---|
| `attribute_key` | `module_tj_max` |
| `display_name` | Module max junction temperature |
| `spec_group` | Thermal |
| `raw_labels` | `Module Max Junction Temperature` |
| `value_type` | number |
| `canonical_unit` | °C |
| `metric_family` | `temp_module_junction` |
| `applies_to` | System-on-Module; Developer Kit |
| `products_column` | `module_tj_max_c` |
| `coverage` | 5 |
| `description` | Max silicon junction temperature (Tj). **Not** an ambient operating temperature; do not compare with `device_op_temp_max`. |

## Sheet: `Sources`

`source_file`, `sha256`, `size_bytes`, `page_count`, `pdf_title_meta`, `pdf_producer`,
`product_id`, `title_text`, `summary_page`, `table_rows`, `specs_written`,
`issues_error`, `issues_warning`, `issues_info`, `status` (ok · warning · failed), `error`.

## Sheet: `Issues`

`issue_id`, `severity` (error · warning · info), `code`, `product_id`, `source_file`,
`page`, `attribute_key`, `message`, `suggested_action`, `details`. Codes are listed in
`extraction_strategy.md` §7.

---

## Pydantic models (`src/rapidflare_fde/catalog/schema.py`)

Design-level definitions (Pydantic v2). The implementation may add helpers but not fields
without updating this doc.

```python
from enum import StrEnum
from pydantic import BaseModel, Field, model_validator

class ValueType(StrEnum):
    INTEGER = "integer"; NUMBER = "number"; RANGE = "range"; BOOLEAN = "boolean"
    ENUM = "enum"; LIST = "list"; TEXT = "text"
    DIMENSIONS = "dimensions"; FORM_FACTOR = "form_factor"

class Mode(StrEnum):
    BASE = "base"; SUPER = "super"

class SourceRegion(StrEnum):
    TABLE = "table"; SUMMARY = "summary"; TITLE = "title"
    PDF_METADATA = "pdf_metadata"; FILENAME = "filename"; DERIVED = "derived"

class Category(StrEnum):
    MODULE = "System-on-Module"; DEV_KIT = "Developer Kit"
    BOARD_KIT = "Board Kit"; EDGE_SYSTEM = "Edge AI System"

class Lifecycle(StrEnum):
    ACTIVE = "Active"; EOL = "EOL"; NOT_STATED = "Not stated"

class Severity(StrEnum):
    ERROR = "error"; WARNING = "warning"; INFO = "info"


class Provenance(BaseModel):
    source_file: str
    page: int = Field(ge=1)
    region: SourceRegion
    table_row: int | None = Field(default=None, ge=1)
    method: str                                   # "pdfplumber.table" | "regex:S03" | ...


class ProductSpecification(BaseModel):
    product_id: str
    attribute_key: str
    mode: Mode = Mode.BASE
    spec_group: str
    attribute_raw: str
    value_raw: str = Field(min_length=1)
    value_type: ValueType
    value_num: int | float | None = None
    value_min: float | None = None
    value_max: float | None = None
    value_bool: bool | None = None
    value_text: str | None = None
    value_list: list[str] | None = None
    value_parts: list[float] | None = None
    unit: str | None = None
    qualifiers: dict[str, str] = {}
    provenance: Provenance
    warnings: list[str] = []

    @model_validator(mode="after")
    def _consistent(self):
        # range: min <= max; boolean only True (datasheets print "Yes" only);
        # typed slot matching value_type must be set unless VALUE_PARSE_FAILED in warnings
        ...


class AttributeDefinition(BaseModel):
    key: str                                      # snake_case, unique
    display_name: str
    spec_group: str
    raw_labels: dict[str, Mode]                   # exact label -> mode
    value_type: ValueType
    canonical_unit: str | None = None
    unit_aliases: dict[str, float] = {}           # unit -> factor to canonical, e.g. {"GFLOPS": 0.001}
    metric_family: str | None = None              # comparability group
    allowed_values: list[str] | None = None       # for enums; unknown -> warning, value kept
    applies_to: set[Category] = set()
    core_for: set[Category] = set()               # missing -> MISSING_CORE_ATTRIBUTE
    product_columns: dict[Mode, str] = {}         # wide column(s) this feeds
    description: str


class Product(BaseModel):
    """One generated Products row (built by products_view.py, never hand-edited)."""
    product_id: str
    columns: dict[str, int | float | str | bool | None]   # the 67 wide columns; None = not stated
    column_provenance: dict[str, Provenance]              # spec citation per populated cell
    column_notes: dict[str, str]                          # derivation note when there is no spec
    # invariant: every non-empty column has exactly one source (citation or note)


class SourceDocument(BaseModel):
    source_file: str
    sha256: str
    size_bytes: int
    page_count: int | None = None
    pdf_title_meta: str | None = None
    pdf_producer: str | None = None
    product_id: str | None = None
    title_text: str | None = None
    summary_page: int | None = None
    table_rows: int = 0
    specs_written: int = 0
    status: str                                   # ok | warning | failed
    error: str | None = None


class ExtractionIssue(BaseModel):
    issue_id: str                                 # deterministic: f"{source_file}:{code}:{seq}"
    severity: Severity
    code: str
    product_id: str | None = None
    source_file: str | None = None
    page: int | None = None
    attribute_key: str | None = None
    message: str
    details: dict[str, str] = {}
```

### Type choices

| Data | Model field | Excel cell | Reason |
|---|---|---|---|
| Counts (cores, ports) | `value_num: int` | integer | Exact, filterable |
| Measurements (GB, TOPS, °C) | `value_num: float` (int if printed as an integer) | number | Keeps `204.8`, `0.236` as printed |
| Ranges (power, voltage) | `value_min`, `value_max` | two numbers | Allows `power_max_w <= 25` filters |
| Flags (HDMI, PoE) | `value_bool: True` | `TRUE` | Only "Yes" appears in the sources; absence is unknown |
| Enumerations (memory type, arch) | `value_text` + `allowed_values` check | text | Unknown value → warning, kept |
| Lists (certifications, mounting) | `value_list: list[str]` | `"; "`-joined | Filter with "contains" |
| Free text (shock, vibration) | `value_text` | text | Standards text is not safely parseable |
| Dimensions / form factor | `value_parts` + `qualifiers` | `"; "`-joined + raw | Axis order is not labelled in source |

### Identity model (implemented)

`ProductIdentity` (in `catalog/schema.py`) is the output of identity resolution, before specs
are pivoted. It carries `product_id`, `product_name` + `name_source`, `display_name`,
`manufacturer` + `manufacturer_source`, `device_type`, `category` + `category_source`,
`compute_platform`, `compute_module_family`, `compute_module`, `compute_module_product_id`,
`module_relationship` (`is_module` · `linked` · `not_in_catalog` · `family_only` · `not_stated`),
`module_family_candidates`, `lifecycle_status` + `lifecycle_source`, and `field_provenance`
(page/row citations for table-derived identity fields). Model invariants: a value and its source
are set together, and `compute_module_product_id` is set only when the relationship is `linked`.
