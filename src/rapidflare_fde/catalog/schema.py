"""Pydantic models shared by ingestion, catalog loading and the agent.

See docs/catalog_schema.md. The models enforce the catalog's core invariants:

* every specification carries provenance (file + page >= 1);
* raw text is always kept next to normalised values;
* the typed value slot matching ``value_type`` is populated, unless the row is
  explicitly flagged ``VALUE_PARSE_FAILED`` (raw value kept, nothing invented);
* ranges are ordered (min <= max).
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

VALUE_PARSE_FAILED = "VALUE_PARSE_FAILED"


class ValueType(StrEnum):
    INTEGER = "integer"
    NUMBER = "number"
    RANGE = "range"
    BOOLEAN = "boolean"
    ENUM = "enum"
    LIST = "list"
    TEXT = "text"
    DIMENSIONS = "dimensions"
    FORM_FACTOR = "form_factor"


class Mode(StrEnum):
    BASE = "base"
    SUPER = "super"


class SourceRegion(StrEnum):
    TABLE = "table"
    SUMMARY = "summary"
    TITLE = "title"
    PDF_METADATA = "pdf_metadata"
    FILENAME = "filename"
    DERIVED = "derived"


class Category(StrEnum):
    MODULE = "System-on-Module"
    DEV_KIT = "Developer Kit"
    BOARD_KIT = "Board Kit"
    EDGE_SYSTEM = "Edge AI System"


class Lifecycle(StrEnum):
    ACTIVE = "Active"
    EOL = "EOL"
    NOT_STATED = "Not stated"


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class ModuleRelationship(StrEnum):
    """How a product relates to the NVIDIA compute module it is built on."""

    IS_MODULE = "is_module"            # the product is itself a compute module
    LINKED = "linked"                  # named module found in this catalog
    NOT_IN_CATALOG = "not_in_catalog"  # module named, but no matching catalog product
    FAMILY_ONLY = "family_only"        # only the module family is stated; exact module unknown
    NOT_STATED = "not_stated"          # neither module nor family stated


class SourceStatus(StrEnum):
    OK = "ok"
    WARNING = "warning"
    FAILED = "failed"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class Provenance(_Model):
    source_file: str = Field(min_length=1)
    page: int = Field(ge=1)
    region: SourceRegion
    table_row: int | None = Field(default=None, ge=1)
    method: str = Field(min_length=1)

    @model_validator(mode="after")
    def _table_rows_need_index(self) -> Provenance:
        if self.region is SourceRegion.TABLE and self.table_row is None:
            raise ValueError("table provenance requires table_row")
        if self.region is not SourceRegion.TABLE and self.table_row is not None:
            raise ValueError("table_row is only valid for table provenance")
        return self

    def cite(self) -> str:
        """Short human-readable citation, e.g. 'X.pdf p.2 (table row 7)'."""
        where = f"table row {self.table_row}" if self.table_row else self.region.value
        return f"{self.source_file} p.{self.page} ({where})"


class ProductSpecification(_Model):
    product_id: str = Field(min_length=1)
    attribute_key: str = Field(min_length=1)
    mode: Mode = Mode.BASE
    spec_group: str
    attribute_raw: str = Field(min_length=1)
    value_raw: str = Field(min_length=1)
    value_type: ValueType
    # StrictInt first so integers are never coerced to floats (1792 stays 1792).
    value_num: StrictInt | float | None = None
    value_min: StrictInt | float | None = None
    value_max: StrictInt | float | None = None
    value_bool: bool | None = None
    value_text: str | None = None
    value_list: list[str] | None = None
    value_parts: list[float] | None = None
    unit: str | None = None
    qualifiers: dict[str, str] = Field(default_factory=dict)
    provenance: Provenance
    warnings: list[str] = Field(default_factory=list)

    @property
    def parse_failed(self) -> bool:
        return VALUE_PARSE_FAILED in self.warnings

    @property
    def key(self) -> tuple[str, str, Mode, SourceRegion]:
        return (self.product_id, self.attribute_key, self.mode, self.provenance.region)

    @model_validator(mode="after")
    def _consistent(self) -> ProductSpecification:
        if (
            self.value_min is not None
            and self.value_max is not None
            and self.value_min > self.value_max
        ):
            raise ValueError(f"range inverted: {self.value_min} > {self.value_max}")
        if self.value_type is ValueType.INTEGER and isinstance(self.value_num, float):
            raise ValueError("integer value_type requires an int value_num")
        if not self.parse_failed and not self._typed_slot_present():
            raise ValueError(
                f"value_type={self.value_type} but its typed slot is empty "
                f"(flag {VALUE_PARSE_FAILED} if the raw value could not be parsed)"
            )
        return self

    def _typed_slot_present(self) -> bool:
        match self.value_type:
            case ValueType.INTEGER | ValueType.NUMBER:
                return self.value_num is not None
            case ValueType.RANGE:
                return self.value_min is not None and self.value_max is not None
            case ValueType.BOOLEAN:
                return self.value_bool is not None
            case ValueType.ENUM | ValueType.TEXT:
                return self.value_text is not None
            case ValueType.LIST:
                return bool(self.value_list)
            case ValueType.DIMENSIONS | ValueType.FORM_FACTOR:
                return bool(self.value_parts)
        return False  # pragma: no cover


class AttributeDefinition(_Model):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    display_name: str
    spec_group: str
    raw_labels: dict[str, Mode] = Field(default_factory=dict)
    value_type: ValueType
    canonical_unit: str | None = None
    unit_aliases: dict[str, float] = Field(default_factory=dict)
    metric_family: str | None = None
    allowed_values: list[str] | None = None
    applies_to: set[Category] = Field(default_factory=set)
    core_for: set[Category] = Field(default_factory=set)
    product_columns: dict[Mode, str] = Field(default_factory=dict)
    description: str = Field(min_length=1)


class ProductIdentity(_Model):
    """Resolved identity of one datasheet's product (before specs are pivoted).

    Optional fields stay ``None`` when the datasheet does not establish them;
    the matching issue explains why. ``*_source`` records where each value came
    from. ``field_provenance`` holds page/row citations for table-derived fields.
    """

    product_id: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    source_file: str = Field(min_length=1)
    product_name: str = Field(min_length=1)
    name_source: SourceRegion
    display_name: str = Field(min_length=1)
    manufacturer: str | None = None
    manufacturer_source: SourceRegion | None = None
    device_type: str | None = None
    category: Category | None = None
    category_source: SourceRegion | None = None
    compute_platform: str | None = None
    compute_module_family: str | None = None
    compute_module: str | None = None
    compute_module_product_id: str | None = None
    module_relationship: ModuleRelationship = ModuleRelationship.NOT_STATED
    module_family_candidates: list[str] = Field(default_factory=list)
    lifecycle_status: Lifecycle = Lifecycle.NOT_STATED
    lifecycle_source: SourceRegion | None = None
    field_provenance: dict[str, Provenance] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _sources_match_values(self) -> ProductIdentity:
        if (self.manufacturer is None) != (self.manufacturer_source is None):
            raise ValueError("manufacturer and manufacturer_source must be set together")
        if (self.category is None) != (self.category_source is None):
            raise ValueError("category and category_source must be set together")
        if self.module_relationship is ModuleRelationship.LINKED:
            if not self.compute_module_product_id:
                raise ValueError("linked relationship requires compute_module_product_id")
        elif self.compute_module_product_id:
            raise ValueError("compute_module_product_id is only valid when linked")
        return self


WideValue = StrictInt | float | str | bool | None


class Product(_Model):
    """One generated row of the Products sheet (docs/catalog_schema.md).

    Built only from ``ProductIdentity`` + ``ProductSpecification`` records by
    ``ingestion/products_view.py``; never edited by hand. ``columns`` holds the
    curated wide values (``None`` = not stated). Every populated cell is explained
    by either a spec citation (``column_provenance``) or a derivation note
    (``column_notes``); these become Excel cell comments.
    """

    product_id: str = Field(min_length=1)
    columns: dict[str, WideValue] = Field(default_factory=dict)
    column_provenance: dict[str, Provenance] = Field(default_factory=dict)
    column_notes: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _every_value_explained(self) -> Product:
        for col, value in self.columns.items():
            if value is not None and col not in self.column_provenance and col not in self.column_notes:
                raise ValueError(f"column {col!r} has a value but no source")
        for col in [*self.column_provenance, *self.column_notes]:
            if self.columns.get(col) is None:
                raise ValueError(f"source recorded for empty column {col!r}")
        return self

    def comment(self, column: str) -> str | None:
        if column in self.column_provenance:
            return self.column_provenance[column].cite()
        return self.column_notes.get(column)


class SourceDocument(_Model):
    source_file: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(ge=0)
    page_count: int | None = Field(default=None, ge=0)
    pdf_title_meta: str | None = None
    pdf_producer: str | None = None
    product_id: str | None = None
    title_text: str | None = None
    summary_page: int | None = Field(default=None, ge=1)
    table_rows: int = Field(default=0, ge=0)
    specs_written: int = Field(default=0, ge=0)
    issues_error: int = Field(default=0, ge=0)
    issues_warning: int = Field(default=0, ge=0)
    issues_info: int = Field(default=0, ge=0)
    status: SourceStatus
    error: str | None = None

    @model_validator(mode="after")
    def _failed_needs_error(self) -> SourceDocument:
        if self.status is SourceStatus.FAILED and not self.error:
            raise ValueError("failed source requires an error message")
        return self


class ExtractionIssue(_Model):
    issue_id: str = Field(min_length=1)
    severity: Severity
    code: str = Field(pattern=r"^[A-Z][A-Z0-9_]*$")
    product_id: str | None = None
    source_file: str | None = None
    page: int | None = Field(default=None, ge=1)
    attribute_key: str | None = None
    message: str = Field(min_length=1)
    suggested_action: str | None = None
    details: dict[str, str] = Field(default_factory=dict)
