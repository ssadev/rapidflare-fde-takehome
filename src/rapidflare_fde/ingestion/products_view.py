"""Products view: Specifications (long) + identities -> one row per product.

Rules (docs/catalog_schema.md, "Pivot rules"):

1. Each wide column is fed by exactly one (attribute_key, mode), declared in the
   attribute registry (``AttributeDefinition.product_columns``).
2. No fill-down: a Super column is filled only from a ``mode=super`` row.
3. Ranges fan out to ``{bound}`` = min/max columns; lists are joined with "; ";
   dimensions/form factor keep their printed text.
4. Table rows win over summary rows. Summary rows flagged SUMMARY_TABLE_CONFLICT
   and rows that failed to parse never feed a column.
5. Identity columns come from ``ProductIdentity``. Every populated cell gets a
   citation or a derivation note (shown as an Excel comment).

Nothing is computed that the datasheets do not state.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from rapidflare_fde.catalog.schema import (
    Mode,
    Product,
    ProductIdentity,
    ProductSpecification,
    Provenance,
    SourceRegion,
    ValueType,
    WideValue,
)
from rapidflare_fde.ingestion.attribute_registry import REGISTRY
from rapidflare_fde.ingestion.summary_extractor import SUMMARY_TABLE_CONFLICT

PRODUCT_COLUMN_GROUPS: dict[str, list[str]] = {
    "Identity": [
        "product_id", "display_name", "product_name", "manufacturer", "category", "device_type",
        "product_line", "compute_platform", "module_family", "compute_module",
        "compute_module_product_id", "module_relationship", "module_family_candidates",
        "lifecycle_status", "lifecycle_until",
    ],
    "Compute": ["gpu_architecture", "cuda_cores", "tensor_cores", "nvdla_engines", "cpu_cores",
                "cpu_type"],
    "Memory / storage": ["memory_gb", "memory_type", "memory_bw_gbps", "memory_bw_super_gbps",
                         "storage_gb"],
    "AI performance": ["ai_tops", "ai_tops_super", "ai_tops_basis", "fp4_tflops", "fp32_tflops",
                       "fp32_tflops_super", "fp16_tflops"],
    "Power": ["power_min_w", "power_max_w", "power_super_min_w", "power_super_max_w",
              "input_v_min", "input_v_max", "max_power_w"],
    "Thermal": ["op_temp_min_c", "op_temp_max_c", "module_ttp_max_c", "module_tj_max_c", "cooling"],
    "I/O": ["ethernet_ports", "max_ethernet_gbps", "poe_ports", "poe_standard", "usb_ports",
            "can_ports", "serial_ports", "camera_inputs_mipi", "camera_inputs_gmsl", "m2_slots"],
    "Mechanical / compliance": ["form_factor", "dimensions_mm", "weight_g", "ip_rating",
                                "mounting", "certifications", "sdk_support", "cellular"],
    "Source": ["source_file", "pages", "summary", "issue_count"],
}
PRODUCT_COLUMNS: list[str] = [c for cols in PRODUCT_COLUMN_GROUPS.values() for c in cols]

# Columns filled from ProductIdentity / document data instead of the registry pivot.
IDENTITY_COLUMNS = frozenset({
    "product_id", "display_name", "product_name", "manufacturer", "category",
    "compute_module_product_id", "module_relationship", "module_family_candidates",
    "ai_tops_basis", "source_file", "pages", "summary", "issue_count",
})


def registry_column_map() -> dict[str, tuple[str, Mode, str | None]]:
    """wide column -> (attribute_key, mode, bound) where bound is 'min'/'max' for ranges."""
    out: dict[str, tuple[str, Mode, str | None]] = {}
    for d in REGISTRY.values():
        for mode, col in d.product_columns.items():
            if "{bound}" in col:
                for bound in ("min", "max"):
                    out[col.format(bound=bound)] = (d.key, mode, bound)
            else:
                out[col] = (d.key, mode, None)
    return out


_COLUMN_MAP = registry_column_map()
_SOURCE_LABEL = {
    SourceRegion.TABLE: "spec table", SourceRegion.SUMMARY: "summary paragraph",
    SourceRegion.TITLE: "datasheet title", SourceRegion.PDF_METADATA: "PDF metadata Title",
    SourceRegion.FILENAME: "filename", SourceRegion.DERIVED: "classification rule",
}


@dataclass(frozen=True)
class DocInfo:
    """Per-product document facts the view needs (from RawDocument)."""

    source_file: str
    page_count: int | None
    summary_text: str | None
    summary_page: int | None


def _wide_value(s: ProductSpecification, bound: str | None) -> WideValue:
    match s.value_type:
        case ValueType.INTEGER | ValueType.NUMBER:
            return s.value_num
        case ValueType.RANGE:
            return s.value_min if bound == "min" else s.value_max if bound == "max" else None
        case ValueType.BOOLEAN:
            return s.value_bool
        case ValueType.ENUM | ValueType.TEXT:
            return s.value_text
        case ValueType.LIST:
            return "; ".join(s.value_list) if s.value_list else None
        case ValueType.DIMENSIONS | ValueType.FORM_FACTOR:
            return s.value_raw
    return None


def _eligible(s: ProductSpecification) -> bool:
    return not s.parse_failed and SUMMARY_TABLE_CONFLICT not in s.warnings


def _perf_basis(specs: list[ProductSpecification]) -> tuple[str | None, str | None]:
    """Precision/sparsity of the TOPS figures, only where stated (table basis or a matching
    summary claim). Never inferred. Examples: 'INT8 sparse' (base only),
    'super: INT8' (super only), 'base: INT8; super: INT8' (both)."""
    tops = sorted((s for s in specs if s.attribute_key == "ai_perf_tops"
                   and s.provenance.region is SourceRegion.TABLE and "precision" in s.qualifiers),
                  key=lambda s: s.mode is not Mode.BASE)
    if not tops:
        return None, None
    def label(s: ProductSpecification) -> str:
        return " ".join(filter(None, (s.qualifiers["precision"], s.qualifiers.get("sparsity"))))
    if len(tops) == 1 and tops[0].mode is Mode.BASE:
        value = label(tops[0])
    else:
        value = "; ".join(f"{s.mode.value}: {label(s)}" for s in tops)
    note = f"{tops[0].provenance.source_file}: " + ", ".join(
        f"{s.mode.value} basis from {s.qualifiers.get('basis_source', 'table')}" for s in tops)
    return value, note


def build_product(
    identity: ProductIdentity, specs: list[ProductSpecification], doc: DocInfo,
    open_issue_count: int,
) -> Product:
    cols: dict[str, WideValue] = {c: None for c in PRODUCT_COLUMNS}
    prov: dict[str, Provenance] = {}
    notes: dict[str, str] = {}
    src = identity.source_file

    # ---- registry pivot (table first, then summary; first eligible row wins)
    by_key_mode: dict[tuple[str, Mode], list[ProductSpecification]] = defaultdict(list)
    for s in sorted(specs, key=lambda s: s.provenance.region is not SourceRegion.TABLE):
        if _eligible(s):
            by_key_mode[(s.attribute_key, s.mode)].append(s)
    for col in PRODUCT_COLUMNS:
        if col in IDENTITY_COLUMNS or col not in _COLUMN_MAP:
            continue
        key, mode, bound = _COLUMN_MAP[col]
        rows = by_key_mode.get((key, mode))
        if rows:
            value = _wide_value(rows[0], bound)
            if value is not None:
                cols[col] = value
                prov[col] = rows[0].provenance

    # ---- identity / derived columns
    def put(col: str, value: WideValue, note: str | None = None,
            p: Provenance | None = None) -> None:
        if value is None or value == "" or value == []:
            return
        cols[col] = value
        if p is not None:
            prov[col] = p
        else:
            notes[col] = note or "derived"

    put("product_id", identity.product_id, f"Derived from filename {src}")
    put("product_name", identity.product_name,
        f"{src}: {_SOURCE_LABEL[identity.name_source]}",
        identity.field_provenance.get("product_name"))
    put("display_name", identity.display_name, "Manufacturer + product name")
    if identity.manufacturer:
        put("manufacturer", identity.manufacturer,
            f"{src}: {_SOURCE_LABEL[identity.manufacturer_source]}",  # type: ignore[index]
            identity.field_provenance.get("manufacturer"))
    if identity.category:
        if identity.category_source is SourceRegion.TABLE and "device_type" in identity.field_provenance:
            put("category", identity.category.value, p=identity.field_provenance["device_type"])
        else:
            put("category", identity.category.value,
                f"{src}: derived by rule (no Device Type printed; Manufacturer row and module "
                "family present)")
    rel = identity.module_relationship
    put("module_relationship", rel.value, f"Derived by module linking: {rel.value}")
    if identity.compute_module_product_id:
        put("compute_module_product_id", identity.compute_module_product_id,
            f"Exact name match of Compute Modules '{identity.compute_module}'")
    if identity.module_family_candidates:
        put("module_family_candidates", "; ".join(identity.module_family_candidates),
            "Catalog modules in the same family. Candidates only; the exact module is not stated")
    basis, basis_note = _perf_basis(specs)
    if basis:
        put("ai_tops_basis", basis, basis_note)
    put("source_file", src, "Input PDF filename")
    put("pages", doc.page_count, "PDF page count")
    if doc.summary_text and doc.summary_page:
        put("summary", doc.summary_text, p=Provenance(
            source_file=src, page=doc.summary_page, region=SourceRegion.SUMMARY,
            method="pdfplumber.font_size"))
    put("issue_count", open_issue_count, "Open issues (error + warning) for this product in Issues")
    return Product(product_id=identity.product_id, columns=cols, column_provenance=prov,
                   column_notes=notes)


def build_products(
    identities: list[ProductIdentity], specs: list[ProductSpecification],
    docs: dict[str, DocInfo], open_issue_counts: dict[str, int],
) -> list[Product]:
    by_pid: dict[str, list[ProductSpecification]] = defaultdict(list)
    for s in specs:
        by_pid[s.product_id].append(s)
    return [
        build_product(i, by_pid.get(i.product_id, []), docs[i.product_id],
                      open_issue_counts.get(i.product_id, 0))
        for i in sorted(identities, key=lambda i: i.product_id)
    ]
