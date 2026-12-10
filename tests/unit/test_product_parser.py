from pathlib import Path

import pytest
from pydantic import ValidationError

from rapidflare_fde.catalog.schema import (
    Category,
    Lifecycle,
    ModuleRelationship,
    ProductIdentity,
    SourceRegion,
)
from rapidflare_fde.ingestion.pdf_reader import RawDocument
from rapidflare_fde.ingestion.product_parser import (
    check_duplicates,
    classify_category,
    display_name,
    link_modules,
    manufacturer_from_filename,
    manufacturer_from_metadata,
    name_from_filename,
    product_id_from_filename,
    resolve_identity,
    resolve_lifecycle,
)
from rapidflare_fde.ingestion.table_extractor import RawRow


def make_doc(source_file, title=None, meta_title=None, rows=()):
    raw_rows = [RawRow(page, i + 1, g, a, v, (g, a, v)) for i, (page, g, a, v) in enumerate(rows)]
    return RawDocument(
        path=Path(source_file), source_file=source_file, sha256="0" * 64, size_bytes=1,
        page_count=1, metadata={"Title": meta_title} if meta_title else {},
        title_text=title, title_page=1 if title else None, rows=raw_rows,
    )


def codes(result):
    return [i.code for i in result.issues]


# ------------------------------------------------------------------ helpers

@pytest.mark.parametrize(
    "file,pid",
    [
        ("NVIDIA_Jetson_AGX_Orin_64GB_datasheet.pdf", "nvidia-jetson-agx-orin-64gb"),
        ("AI_Blox_Blox_MX1010_1_datasheet.pdf", "ai-blox-blox-mx1010-1"),
        ("Seeed_Studio_reComputer_Industrial_J2012_datasheet.pdf",
         "seeed-studio-recomputer-industrial-j2012"),
        ("Weird  Name (v2).pdf", "weird-name-v2"),
    ],
)
def test_product_id_stable_slug(file, pid):
    assert product_id_from_filename(file) == pid
    assert product_id_from_filename(file) == product_id_from_filename(file)


def test_name_from_filename():
    assert name_from_filename("Vecow_EAC_2100_datasheet.pdf") == "Vecow EAC 2100"


@pytest.mark.parametrize(
    "meta,name,expected",
    [
        ("NVIDIA Jetson Nano datasheet (sample)", "Jetson Nano", "NVIDIA"),
        ("AI Blox Blox - MX1010-1 datasheet (sample)", "Blox - MX1010-1", "AI Blox"),
        ("Seeed Studio reComputer Industrial J2012 datasheet (sample)",
         "reComputer Industrial J2012", "Seeed Studio"),
        ("Jetson Nano datasheet", "Jetson Nano", None),            # no prefix
        ("Something else entirely", "Jetson Nano", None),          # title not contained
        (None, "Jetson Nano", None),
    ],
)
def test_manufacturer_from_metadata(meta, name, expected):
    assert manufacturer_from_metadata(meta, name) == expected


@pytest.mark.parametrize(
    "file,name,expected",
    [
        ("NVIDIA_Jetson_Nano_datasheet.pdf", "Jetson Nano", "NVIDIA"),
        ("AI_Blox_Blox_MX1010_1_datasheet.pdf", "Blox - MX1010-1", "AI Blox"),
        ("Aetina_AIB_MN33_S1_datasheet.pdf", "AIB-MN33-S1", "Aetina"),
        ("Seeed_Studio_reComputer_Industrial_J2012_datasheet.pdf",
         "reComputer Industrial J2012", "Seeed Studio"),
        ("Jetson_Nano_datasheet.pdf", "Jetson Nano", None),        # nothing before the name
        ("Foo_Bar_datasheet.pdf", "Jetson Nano", None),            # name absent
    ],
)
def test_manufacturer_from_filename(file, name, expected):
    assert manufacturer_from_filename(file, name) == expected


def test_display_name():
    assert display_name("NVIDIA", "Jetson Nano") == "NVIDIA Jetson Nano"
    assert display_name("Aetina", "Aetina AIB-MN33-S1") == "Aetina AIB-MN33-S1"
    assert display_name(None, "X") == "X"


@pytest.mark.parametrize(
    "device_type,cat",
    [("System-on-Module", Category.MODULE), ("Developer Kit", Category.DEV_KIT),
     ("Board Kit", Category.BOARD_KIT), ("developer kit", Category.DEV_KIT)],
)
def test_category_from_device_type(device_type, cat):
    c, src, issues = classify_category(device_type, False, "Jetson Nano")
    assert (c, src, issues) == (cat, SourceRegion.TABLE, [])


def test_category_edge_system_rule():
    c, src, issues = classify_category(None, True, "Jetson Xavier NX")
    assert (c, src) == (Category.EDGE_SYSTEM, SourceRegion.DERIVED)
    assert issues[0].code == "CATEGORY_DERIVED"


@pytest.mark.parametrize("has_mfr,family", [(True, None), (False, "Jetson Nano"), (False, None)])
def test_category_unresolved_when_rule_not_met(has_mfr, family):
    c, src, issues = classify_category(None, has_mfr, family)
    assert c is None and src is None and issues[0].code == "CATEGORY_UNRESOLVED"


def test_unknown_device_type_not_guessed():
    c, _, issues = classify_category("Carrier Board", True, "Jetson Nano")
    assert c is None and issues[0].code == "UNEXPECTED_DEVICE_TYPE"


def test_lifecycle():
    assert resolve_lifecycle("EOL") == (Lifecycle.EOL, [])
    assert resolve_lifecycle("Active") == (Lifecycle.ACTIVE, [])
    assert resolve_lifecycle(None) == (Lifecycle.NOT_STATED, [])     # never defaulted to Active
    status, issues = resolve_lifecycle("NRND")
    assert status is Lifecycle.NOT_STATED and issues[0].code == "UNEXPECTED_LIFECYCLE_VALUE"


# --------------------------------------------------------- resolve_identity

def test_partner_identity_from_table():
    doc = make_doc(
        "Acme_Box_1_datasheet.pdf", title="Box-1", meta_title="Acme Box-1 datasheet (sample)",
        rows=[(1, "Identity", "Manufacturer", "Acme"), (2, "Identity", "Lifecycle Status", "EOL"),
              (2, "Compatibility", "Compute Modules", "Jetson Nano"),
              (2, "Compatibility", "Compute Module Families", "Jetson Nano")],
    )
    r = resolve_identity(doc)
    i = r.identity
    assert (i.manufacturer, i.manufacturer_source) == ("Acme", SourceRegion.TABLE)
    assert (i.category, i.lifecycle_status) == (Category.EDGE_SYSTEM, Lifecycle.EOL)
    assert i.display_name == "Acme Box-1" and i.compute_module == "Jetson Nano"
    assert i.field_provenance["lifecycle_status"].page == 2
    assert i.field_provenance["manufacturer"].table_row == 1
    assert codes(r) == ["CATEGORY_DERIVED"]


def test_manufacturer_falls_back_to_metadata_then_filename():
    meta = resolve_identity(make_doc("NVIDIA_Jetson_Nano_datasheet.pdf", title="Jetson Nano",
                                     meta_title="NVIDIA Jetson Nano datasheet (sample)",
                                     rows=[(1, "Identity", "Device Type", "System-on-Module")]))
    assert (meta.identity.manufacturer, meta.identity.manufacturer_source) == \
        ("NVIDIA", SourceRegion.PDF_METADATA)
    assert codes(meta) == ["MANUFACTURER_DERIVED"]

    fname = resolve_identity(make_doc("NVIDIA_Jetson_Nano_datasheet.pdf", title="Jetson Nano",
                                      rows=[(1, "Identity", "Device Type", "System-on-Module")]))
    assert (fname.identity.manufacturer, fname.identity.manufacturer_source) == \
        ("NVIDIA", SourceRegion.FILENAME)


def test_manufacturer_mismatch_reported():
    r = resolve_identity(make_doc("Acme_Box_1_datasheet.pdf", title="Box-1",
                                  meta_title="Other Co Box-1 datasheet",
                                  rows=[(1, "Identity", "Manufacturer", "Acme")]))
    assert r.identity.manufacturer == "Acme"                       # table wins
    assert "MANUFACTURER_MISMATCH" in codes(r)


def test_missing_manufacturer_is_error_not_invented():
    r = resolve_identity(make_doc("Box_datasheet.pdf", title="Box"))
    assert r.identity.manufacturer is None and r.identity.manufacturer_source is None
    issue = next(i for i in r.issues if i.code == "MISSING_MANUFACTURER")
    assert issue.effective_severity.value == "error"
    assert r.identity.display_name == "Box"


def test_missing_title_uses_filename_with_warning():
    r = resolve_identity(make_doc("Acme_Box_1_datasheet.pdf"))
    assert r.identity.product_name == "Acme Box 1"
    assert r.identity.name_source is SourceRegion.FILENAME
    assert "NAME_FROM_FILENAME" in codes(r)


def test_failed_document_still_gets_identity():
    doc = make_doc("Broken_Thing_datasheet.pdf")
    doc.error = "cannot open PDF"
    r = resolve_identity(doc)
    assert r.identity.product_id == "broken-thing" and r.identity.category is None


def test_conflicting_identity_rows_reported():
    r = resolve_identity(make_doc("A_B_datasheet.pdf", title="B",
                                  rows=[(1, "Identity", "Manufacturer", "A"),
                                        (2, "Identity", "Manufacturer", "Z")]))
    assert r.identity.manufacturer == "A" and "IDENTITY_FIELD_CONFLICT" in codes(r)


def test_identity_model_invariants():
    base = dict(product_id="x", source_file="x.pdf", product_name="X",
                name_source=SourceRegion.TITLE, display_name="X")
    with pytest.raises(ValidationError):
        ProductIdentity(**base, manufacturer="A")                     # source missing
    with pytest.raises(ValidationError):
        ProductIdentity(**base, module_relationship=ModuleRelationship.LINKED)
    with pytest.raises(ValidationError):
        ProductIdentity(**base, compute_module_product_id="y")        # not linked
    with pytest.raises(ValidationError):
        ProductIdentity(**{**base, "product_id": "Bad ID"})


# -------------------------------------------------------------- link_modules

def ident(pid, name, category, family=None, module=None):
    return ProductIdentity(
        product_id=pid, source_file=f"{pid}.pdf", product_name=name,
        name_source=SourceRegion.TITLE, display_name=name, category=category,
        category_source=SourceRegion.TABLE if category else None,
        compute_module_family=family, compute_module=module,
    )


CATALOG = [
    ident("nx16", "Jetson Xavier NX 16GB", Category.MODULE, "Jetson Xavier NX"),
    ident("nano", "Jetson Nano", Category.MODULE, "Jetson Nano"),
    ident("devkit", "Jetson Nano Dev Kit", Category.DEV_KIT, "Jetson Nano"),
]


def linked(*extra):
    ids, issues = link_modules(CATALOG + list(extra))
    return {i.product_id: i for i in ids}, issues


def test_exact_module_name_links():
    ids, issues = linked(ident("box", "Box", Category.EDGE_SYSTEM, "Jetson Xavier NX",
                               "jetson xavier nx 16GB"))
    assert ids["box"].module_relationship is ModuleRelationship.LINKED
    assert ids["box"].compute_module_product_id == "nx16"
    assert "box" not in issues


def test_similar_name_is_not_linked():
    ids, issues = linked(ident("box", "Box", Category.EDGE_SYSTEM, "Jetson Xavier NX",
                               "Jetson Xavier NX 8GB"))
    assert ids["box"].module_relationship is ModuleRelationship.NOT_IN_CATALOG
    assert ids["box"].compute_module_product_id is None
    assert issues["box"][0].code == "COMPUTE_MODULE_NOT_IN_CATALOG"


def test_family_only_lists_candidates_without_choosing():
    ids, issues = linked(ident("box", "Box", Category.EDGE_SYSTEM, "Jetson Xavier NX"))
    assert ids["box"].module_relationship is ModuleRelationship.FAMILY_ONLY
    assert ids["box"].module_family_candidates == ["nx16"]
    assert ids["box"].compute_module_product_id is None
    assert issues["box"][0].code == "COMPUTE_MODULE_NOT_STATED"


def test_family_candidates_exclude_non_modules():
    ids, _ = linked()
    assert ids["devkit"].module_family_candidates == ["nano"]


def test_link_target_must_be_module():
    ids, issues = linked(ident("box", "Box", Category.EDGE_SYSTEM, "Jetson Nano",
                               "Jetson Nano Dev Kit"))
    assert ids["box"].module_relationship is ModuleRelationship.NOT_IN_CATALOG
    assert issues["box"][0].code == "LINK_TARGET_NOT_MODULE"


def test_modules_are_is_module_and_nothing_stated_is_not_stated():
    ids, _ = linked(ident("mystery", "Mystery", None))
    assert ids["nano"].module_relationship is ModuleRelationship.IS_MODULE
    assert ids["mystery"].module_relationship is ModuleRelationship.NOT_STATED


def test_check_duplicates():
    a = ident("dup", "A", Category.MODULE)
    b = ProductIdentity.model_validate(a.model_dump() | {"source_file": "other.pdf"})
    issues = check_duplicates([a, b], {"dup.pdf": "1" * 64, "other.pdf": "1" * 64})
    assert [i.code for i in issues["dup"]] == ["DUPLICATE_PRODUCT", "DUPLICATE_SOURCE", "DUPLICATE_SOURCE"]
    assert check_duplicates(CATALOG, {}) == {}
