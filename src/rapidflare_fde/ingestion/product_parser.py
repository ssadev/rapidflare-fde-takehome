"""Product identity resolution (docs/extraction_strategy.md section 2.4).

Two passes:

1. ``resolve_identity(doc)``: per datasheet. Name, product_id, manufacturer,
   device type, category, platform/family/module names, lifecycle.
2. ``link_modules(identities)``: across the catalog. Links a partner system to the
   NVIDIA module it names. A link is made only on an exact module-name match.
   A family-only mention stays ``FAMILY_ONLY``, and same-family modules are listed
   as candidates, never chosen.

All rules are deterministic and work on labels and metadata, not on product data.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import PurePath

from rapidflare_fde.catalog.schema import (
    Category,
    Lifecycle,
    ModuleRelationship,
    ProductIdentity,
    Provenance,
    Severity,
    SourceRegion,
)
from rapidflare_fde.ingestion.attribute_registry import resolve_label
from rapidflare_fde.ingestion.issues import IssueDraft
from rapidflare_fde.ingestion.normalizer import clean
from rapidflare_fde.ingestion.pdf_reader import RawDocument
from rapidflare_fde.ingestion.table_extractor import RawRow

# Issue codes
MANUFACTURER_DERIVED = "MANUFACTURER_DERIVED"
MANUFACTURER_MISMATCH = "MANUFACTURER_MISMATCH"
MISSING_MANUFACTURER = "MISSING_MANUFACTURER"
NAME_FROM_FILENAME = "NAME_FROM_FILENAME"
CATEGORY_DERIVED = "CATEGORY_DERIVED"
CATEGORY_UNRESOLVED = "CATEGORY_UNRESOLVED"
UNEXPECTED_DEVICE_TYPE = "UNEXPECTED_DEVICE_TYPE"
UNEXPECTED_LIFECYCLE_VALUE = "UNEXPECTED_LIFECYCLE_VALUE"
IDENTITY_FIELD_CONFLICT = "IDENTITY_FIELD_CONFLICT"
COMPUTE_MODULE_NOT_IN_CATALOG = "COMPUTE_MODULE_NOT_IN_CATALOG"
COMPUTE_MODULE_NOT_STATED = "COMPUTE_MODULE_NOT_STATED"
LINK_TARGET_NOT_MODULE = "LINK_TARGET_NOT_MODULE"
DUPLICATE_PRODUCT = "DUPLICATE_PRODUCT"
DUPLICATE_SOURCE = "DUPLICATE_SOURCE"

DEVICE_TYPE_CATEGORY = {
    "system-on-module": Category.MODULE,
    "developer kit": Category.DEV_KIT,
    "board kit": Category.BOARD_KIT,
}
LIFECYCLE_VALUES = {"active": Lifecycle.ACTIVE, "eol": Lifecycle.EOL}

# Registry keys used for identity
_IDENTITY_KEYS = (
    "manufacturer", "device_type", "lifecycle_status",
    "compute_platform", "compute_module_family", "compute_module",
)
_DATASHEET_SUFFIX = re.compile(r"\s+datasheet\b.*$", re.IGNORECASE)


@dataclass
class IdentityResult:
    identity: ProductIdentity
    issues: list[IssueDraft] = field(default_factory=list)


# ------------------------------------------------------------------- helpers

def file_stem(source_file: str) -> str:
    stem = PurePath(source_file).stem
    return re.sub(r"_datasheet$", "", stem, flags=re.IGNORECASE)


def product_id_from_filename(source_file: str) -> str:
    """'NVIDIA_Jetson_AGX_Orin_64GB_datasheet.pdf' -> 'nvidia-jetson-agx-orin-64gb'."""
    slug = re.sub(r"[^a-z0-9]+", "-", file_stem(source_file).casefold()).strip("-")
    return slug or "unnamed"


def name_from_filename(source_file: str) -> str:
    return clean(file_stem(source_file).replace("_", " ")) or source_file


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.casefold())


def manufacturer_from_metadata(pdf_title: str | None, product_name: str) -> str | None:
    """'AI Blox Blox - MX1010-1 datasheet (sample)' + 'Blox - MX1010-1' -> 'AI Blox'."""
    if not pdf_title:
        return None
    head = clean(_DATASHEET_SUFFIX.sub("", pdf_title))
    name = clean(product_name)
    if head.casefold().endswith(" " + name.casefold()):
        prefix = clean(head[: -len(name)])
        return prefix or None
    return None


def manufacturer_from_filename(source_file: str, product_name: str) -> str | None:
    """Filename parts before the product-name tokens.

    'Seeed_Studio_reComputer_Industrial_J2012' + 'reComputer Industrial J2012'
    -> 'Seeed Studio'.
    """
    parts = [p for p in file_stem(source_file).split("_") if p]
    norm = ["".join(_tokens(p)) for p in parts]
    name_toks = _tokens(product_name)
    n = len(name_toks)
    if not n:
        return None
    for i in range(1, len(parts) - n + 1):
        if norm[i : i + n] == name_toks:
            return " ".join(parts[:i])
    return None


def display_name(manufacturer: str | None, product_name: str) -> str:
    if manufacturer and not product_name.casefold().startswith(manufacturer.casefold()):
        return f"{manufacturer} {product_name}"
    return product_name


def _provenance(source_file: str, r: RawRow) -> Provenance:
    return Provenance(source_file=source_file, page=r.page, region=SourceRegion.TABLE,
                      table_row=r.table_row, method="pdfplumber.table")


def _identity_rows(doc: RawDocument) -> tuple[dict[str, RawRow], list[IssueDraft]]:
    """First row per identity key. A conflicting repeat is reported, not resolved."""
    found: dict[str, RawRow] = {}
    issues: list[IssueDraft] = []
    for r in doc.rows:
        d = resolve_label(r.attribute).definition
        if d is None or d.key not in _IDENTITY_KEYS:
            continue
        if d.key not in found:
            found[d.key] = r
        elif found[d.key].value != r.value:
            issues.append(IssueDraft(
                IDENTITY_FIELD_CONFLICT,
                f"{d.key} printed twice with different values; first one used",
                severity=Severity.WARNING, attribute_key=d.key, page=r.page,
                details={"first": found[d.key].value, "second": r.value},
            ))
    return found, issues


# ------------------------------------------------------------ classification

def classify_category(
    device_type: str | None, has_manufacturer_row: bool, module_family: str | None
) -> tuple[Category | None, SourceRegion | None, list[IssueDraft]]:
    """Deterministic category rule (extraction_strategy.md section 2.4).

    1. Printed Device Type -> mapped category (source: table).
    2. No Device Type, but a Manufacturer row and a module family are printed
       -> Edge AI System (source: derived). This is the partner-system pattern.
    3. Otherwise unresolved (warning). No guessing.
    """
    if device_type:
        cat = DEVICE_TYPE_CATEGORY.get(device_type.casefold())
        if cat:
            return cat, SourceRegion.TABLE, []
        return None, None, [IssueDraft(
            UNEXPECTED_DEVICE_TYPE, f"device type {device_type!r} has no category mapping",
            severity=Severity.WARNING, attribute_key="device_type",
            details={"device_type": device_type},
        )]
    if has_manufacturer_row and module_family:
        return Category.EDGE_SYSTEM, SourceRegion.DERIVED, [IssueDraft(
            CATEGORY_DERIVED,
            "no Device Type printed; classified as Edge AI System because a Manufacturer "
            "row and a compute module family are printed",
            severity=Severity.INFO,
            details={"rule": "no_device_type+manufacturer_row+module_family"},
        )]
    return None, None, [IssueDraft(
        CATEGORY_UNRESOLVED, "category could not be determined from the datasheet",
        severity=Severity.WARNING,
    )]


def resolve_lifecycle(value: str | None) -> tuple[Lifecycle, list[IssueDraft]]:
    if value is None:
        return Lifecycle.NOT_STATED, []
    status = LIFECYCLE_VALUES.get(clean(value).casefold())
    if status:
        return status, []
    return Lifecycle.NOT_STATED, [IssueDraft(
        UNEXPECTED_LIFECYCLE_VALUE, f"lifecycle value {value!r} not recognised; kept as not stated",
        severity=Severity.WARNING, attribute_key="lifecycle_status", details={"value": value},
    )]


# --------------------------------------------------------------- pass 1: doc

def resolve_identity(doc: RawDocument) -> IdentityResult:
    issues: list[IssueDraft] = []
    src = doc.source_file
    rows, row_issues = _identity_rows(doc)
    issues += row_issues
    prov: dict[str, Provenance] = {f"{k}": _provenance(src, r) for k, r in rows.items()}

    # Name
    if doc.title_text:
        name, name_source = doc.title_text, SourceRegion.TITLE
        prov["product_name"] = Provenance(source_file=src, page=doc.title_page or 1,
                                          region=SourceRegion.TITLE, method="pdfplumber.font_size")
    else:
        name, name_source = name_from_filename(src), SourceRegion.FILENAME
        issues.append(IssueDraft(NAME_FROM_FILENAME,
                                 f"no title found; product name {name!r} taken from filename",
                                 severity=Severity.WARNING))

    # Manufacturer: table -> PDF metadata -> filename
    table_mfr = rows["manufacturer"].value if "manufacturer" in rows else None
    meta_mfr = manufacturer_from_metadata(doc.pdf_title, name)
    file_mfr = manufacturer_from_filename(src, name)
    if table_mfr:
        manufacturer, mfr_source = table_mfr, SourceRegion.TABLE
    elif meta_mfr:
        manufacturer, mfr_source = meta_mfr, SourceRegion.PDF_METADATA
    elif file_mfr:
        manufacturer, mfr_source = file_mfr, SourceRegion.FILENAME
    else:
        manufacturer, mfr_source = None, None
    if manufacturer is None:
        issues.append(IssueDraft(MISSING_MANUFACTURER,
                                 "manufacturer not found in table, PDF metadata or filename",
                                 severity=Severity.ERROR))
    elif mfr_source is not SourceRegion.TABLE:
        issues.append(IssueDraft(MANUFACTURER_DERIVED,
                                 f"manufacturer {manufacturer!r} taken from {mfr_source.value}",
                                 severity=Severity.INFO, details={"source": mfr_source.value}))
    # Cross-check every available source against the chosen one.
    for label, other in (("pdf_metadata", meta_mfr), ("filename", file_mfr)):
        if manufacturer and other and other.casefold() != manufacturer.casefold():
            issues.append(IssueDraft(
                MANUFACTURER_MISMATCH,
                f"manufacturer {manufacturer!r} ({mfr_source.value}) differs from {label} {other!r}",
                severity=Severity.WARNING, details={"chosen": manufacturer, label: other},
            ))

    # Device type / category / lifecycle / module references
    device_type = rows["device_type"].value if "device_type" in rows else None
    family = rows["compute_module_family"].value if "compute_module_family" in rows else None
    category, cat_source, cat_issues = classify_category(device_type, "manufacturer" in rows, family)
    issues += cat_issues
    lifecycle, lc_issues = resolve_lifecycle(
        rows["lifecycle_status"].value if "lifecycle_status" in rows else None
    )
    issues += lc_issues

    page_for = {k: r.page for k, r in rows.items()}
    issues = [
        i if i.page or not i.attribute_key else
        IssueDraft(i.code, i.message, i.severity, i.attribute_key,
                   page_for.get(i.attribute_key), i.details)
        for i in issues
    ]

    identity = ProductIdentity(
        product_id=product_id_from_filename(src),
        source_file=src,
        product_name=name,
        name_source=name_source,
        display_name=display_name(manufacturer, name),
        manufacturer=manufacturer,
        manufacturer_source=mfr_source,
        device_type=device_type,
        category=category,
        category_source=cat_source,
        compute_platform=rows["compute_platform"].value if "compute_platform" in rows else None,
        compute_module_family=family,
        compute_module=rows["compute_module"].value if "compute_module" in rows else None,
        module_relationship=(ModuleRelationship.IS_MODULE if category is Category.MODULE
                             else ModuleRelationship.NOT_STATED),
        lifecycle_status=lifecycle,
        lifecycle_source=SourceRegion.TABLE if "lifecycle_status" in rows else None,
        field_provenance=prov,
    )
    return IdentityResult(identity, issues)


# ----------------------------------------------------------- pass 2: catalog

def _norm_name(name: str) -> str:
    return " ".join(_tokens(name))


def link_modules(
    identities: list[ProductIdentity],
) -> tuple[list[ProductIdentity], dict[str, list[IssueDraft]]]:
    """Resolve module relationships across the catalog.

    * category Module                  -> IS_MODULE
    * 'Compute Modules' names a catalog product (exact name, case/punctuation
      insensitive) that is a Module    -> LINKED
    * named but no such catalog module -> NOT_IN_CATALOG (info)
    * only a module family printed     -> FAMILY_ONLY, with same-family catalog
                                          modules listed as candidates (not chosen)
    * nothing printed                  -> NOT_STATED
    """
    by_name: dict[str, list[ProductIdentity]] = defaultdict(list)
    for ident in identities:
        by_name[_norm_name(ident.product_name)].append(ident)
    modules_by_family: dict[str, list[str]] = defaultdict(list)
    for ident in identities:
        if ident.category is Category.MODULE and ident.compute_module_family:
            modules_by_family[ident.compute_module_family.casefold()].append(ident.product_id)

    issues: dict[str, list[IssueDraft]] = defaultdict(list)
    out: list[ProductIdentity] = []
    for ident in identities:
        update: dict = {"compute_module_product_id": None, "module_family_candidates": []}
        if ident.category is Category.MODULE:
            update["module_relationship"] = ModuleRelationship.IS_MODULE
        elif ident.compute_module:
            matches = [m for m in by_name.get(_norm_name(ident.compute_module), [])
                       if m.product_id != ident.product_id]
            targets = [m for m in matches if m.category is Category.MODULE]
            if len(targets) == 1:
                update["module_relationship"] = ModuleRelationship.LINKED
                update["compute_module_product_id"] = targets[0].product_id
            else:
                update["module_relationship"] = ModuleRelationship.NOT_IN_CATALOG
                if matches and not targets:
                    issues[ident.product_id].append(IssueDraft(
                        LINK_TARGET_NOT_MODULE,
                        f"compute module {ident.compute_module!r} matches a catalog product "
                        "that is not a module; not linked",
                        severity=Severity.WARNING, attribute_key="compute_module",
                    ))
                else:
                    issues[ident.product_id].append(IssueDraft(
                        COMPUTE_MODULE_NOT_IN_CATALOG,
                        f"compute module {ident.compute_module!r} is not a product in this catalog",
                        severity=Severity.INFO, attribute_key="compute_module",
                        details={"compute_module": ident.compute_module},
                    ))
        elif ident.compute_module_family:
            cands = sorted(c for c in modules_by_family.get(ident.compute_module_family.casefold(), [])
                           if c != ident.product_id)
            update["module_relationship"] = ModuleRelationship.FAMILY_ONLY
            update["module_family_candidates"] = cands
            issues[ident.product_id].append(IssueDraft(
                COMPUTE_MODULE_NOT_STATED,
                f"only the module family {ident.compute_module_family!r} is stated; "
                "the exact module is unknown",
                severity=Severity.INFO, attribute_key="compute_module_family",
                details={"family_candidates": ", ".join(cands)},
            ))
        else:
            update["module_relationship"] = ModuleRelationship.NOT_STATED
        cite = ident.field_provenance.get("compute_module") or ident.field_provenance.get(
            "compute_module_family")
        if cite and ident.product_id in issues:
            issues[ident.product_id] = [
                i if i.page else IssueDraft(i.code, i.message, i.severity, i.attribute_key,
                                            cite.page, i.details)
                for i in issues[ident.product_id]
            ]
        out.append(ProductIdentity.model_validate(ident.model_dump() | update))
    return out, dict(issues)


def check_duplicates(
    identities: list[ProductIdentity], sha_by_file: dict[str, str]
) -> dict[str, list[IssueDraft]]:
    """DUPLICATE_PRODUCT (error) on product_id collision; DUPLICATE_SOURCE on identical bytes."""
    issues: dict[str, list[IssueDraft]] = defaultdict(list)
    by_id: dict[str, list[ProductIdentity]] = defaultdict(list)
    for ident in identities:
        by_id[ident.product_id].append(ident)
    for pid, group in by_id.items():
        if len(group) > 1:
            files = ", ".join(sorted(g.source_file for g in group))
            issues[pid].append(IssueDraft(DUPLICATE_PRODUCT,
                                          f"product_id {pid!r} produced by several files: {files}",
                                          severity=Severity.ERROR, details={"files": files}))
    by_sha: dict[str, list[str]] = defaultdict(list)
    for ident in identities:
        sha = sha_by_file.get(ident.source_file)
        if sha:
            by_sha[sha].append(ident.product_id)
    for sha, pids in by_sha.items():
        if len(pids) > 1:
            for pid in pids:
                issues[pid].append(IssueDraft(DUPLICATE_SOURCE,
                                              f"identical file content shared by {', '.join(sorted(pids))}",
                                              severity=Severity.WARNING, details={"sha256": sha}))
    return dict(issues)
