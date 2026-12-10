"""Identity resolution on the 20 real datasheets.

Expected values were verified by hand against the PDFs (Phase 1/2 inspection).
"""

from __future__ import annotations

from collections import Counter
from functools import lru_cache
from pathlib import Path

import pytest

from rapidflare_fde.catalog.schema import Category, Lifecycle, ModuleRelationship, SourceRegion
from rapidflare_fde.ingestion.pdf_reader import read_pdf
from rapidflare_fde.ingestion.product_parser import check_duplicates, link_modules, resolve_identity

MOD, DK, BK, ES = Category.MODULE, Category.DEV_KIT, Category.BOARD_KIT, Category.EDGE_SYSTEM
A, E, NS = Lifecycle.ACTIVE, Lifecycle.EOL, Lifecycle.NOT_STATED

# product_id -> (product_name, manufacturer, manufacturer source, category, lifecycle)
EXPECTED = {
    "ai-blox-blox-mx1010-1": ("Blox - MX1010-1", "AI Blox", "table", ES, NS),
    "aetina-aib-mn33-s1": ("AIB-MN33-S1", "Aetina", "table", ES, A),
    "neousys-nru-120s": ("NRU-120S", "Neousys", "table", ES, E),
    "seeed-studio-recomputer-industrial-j2012":
        ("reComputer Industrial J2012", "Seeed Studio", "table", ES, E),
    "vecow-eac-2100": ("EAC-2100", "Vecow", "table", ES, A),
    "nvidia-igx-orin-700": ("IGX Orin 700", "NVIDIA", "pdf_metadata", BK, NS),
    "nvidia-igx-t5000": ("IGX T5000", "NVIDIA", "pdf_metadata", MOD, NS),
    "nvidia-igx-thor-developer-kit-mini":
        ("IGX Thor Developer Kit Mini", "NVIDIA", "pdf_metadata", DK, NS),
    "nvidia-jetson-agx-orin-32gb": ("Jetson AGX Orin 32GB", "NVIDIA", "pdf_metadata", MOD, NS),
    "nvidia-jetson-agx-orin-64gb": ("Jetson AGX Orin 64GB", "NVIDIA", "pdf_metadata", MOD, NS),
    "nvidia-jetson-agx-orin-industrial":
        ("Jetson AGX Orin Industrial", "NVIDIA", "pdf_metadata", MOD, NS),
    "nvidia-jetson-agx-thor-t5000": ("Jetson AGX Thor T5000", "NVIDIA", "pdf_metadata", MOD, NS),
    "nvidia-jetson-agx-xavier-32gb": ("Jetson AGX Xavier 32GB", "NVIDIA", "pdf_metadata", MOD, NS),
    "nvidia-jetson-nano": ("Jetson Nano", "NVIDIA", "pdf_metadata", MOD, NS),
    "nvidia-jetson-orin-nx-16gb": ("Jetson Orin NX 16GB", "NVIDIA", "pdf_metadata", MOD, NS),
    "nvidia-jetson-orin-nano-8gb": ("Jetson Orin Nano 8GB", "NVIDIA", "pdf_metadata", MOD, NS),
    "nvidia-jetson-orin-nano-super-developer-kit":
        ("Jetson Orin Nano Super Developer Kit", "NVIDIA", "pdf_metadata", DK, NS),
    "nvidia-jetson-t4000": ("Jetson T4000", "NVIDIA", "pdf_metadata", MOD, NS),
    "nvidia-jetson-tx2": ("Jetson TX2", "NVIDIA", "pdf_metadata", MOD, E),
    "nvidia-jetson-xavier-nx-16gb": ("Jetson Xavier NX 16GB", "NVIDIA", "pdf_metadata", MOD, NS),
}

# Partner system -> (relationship, printed module, linked product_id, family candidates)
PARTNER_MODULES = {
    "aetina-aib-mn33-s1":
        (ModuleRelationship.NOT_IN_CATALOG, "Jetson Orin NX 8GB", None, []),
    "ai-blox-blox-mx1010-1":
        (ModuleRelationship.FAMILY_ONLY, None, None, ["nvidia-jetson-nano"]),
    "neousys-nru-120s":
        (ModuleRelationship.LINKED, "Jetson AGX Xavier 32GB", "nvidia-jetson-agx-xavier-32gb", []),
    "seeed-studio-recomputer-industrial-j2012":
        (ModuleRelationship.LINKED, "Jetson Xavier NX 16GB", "nvidia-jetson-xavier-nx-16gb", []),
    "vecow-eac-2100":
        (ModuleRelationship.FAMILY_ONLY, None, None, ["nvidia-jetson-xavier-nx-16gb"]),
}


@lru_cache(maxsize=None)
def _resolve(dir_: str):
    docs = [read_pdf(p) for p in sorted(Path(dir_).glob("*.pdf"))]
    results = [resolve_identity(d) for d in docs]
    ids, link_issues = link_modules([r.identity for r in results])
    dup_issues = check_duplicates(ids, {d.source_file: d.sha256 for d in docs})
    doc_issues = {r.identity.product_id: r.issues for r in results}
    return {i.product_id: i for i in ids}, doc_issues, link_issues, dup_issues


@pytest.fixture(scope="module")
def resolved(datasheets_dir):
    return _resolve(str(datasheets_dir))


@pytest.fixture(scope="module")
def ids(resolved):
    return resolved[0]


def test_all_20_resolved_with_unique_ids(ids, resolved):
    assert sorted(ids) == sorted(EXPECTED)
    assert resolved[3] == {}                                  # no duplicate products/sources


@pytest.mark.parametrize("pid", sorted(EXPECTED))
def test_identity(ids, pid):
    name, mfr, mfr_src, cat, lc = EXPECTED[pid]
    i = ids[pid]
    assert i.product_name == name and i.name_source is SourceRegion.TITLE
    assert (i.manufacturer, i.manufacturer_source.value) == (mfr, mfr_src)
    assert i.category is cat and i.lifecycle_status is lc
    assert i.display_name.startswith(mfr)
    assert i.compute_platform in {"NVIDIA Jetson", "NVIDIA IGX"}
    assert i.compute_module_family


def test_no_errors_or_warnings_only_infos(resolved):
    _, doc_issues, link_issues, _ = resolved
    all_issues = [i for v in doc_issues.values() for i in v] + \
                 [i for v in link_issues.values() for i in v]
    assert {i.effective_severity.value for i in all_issues} == {"info"}
    assert Counter(i.code for i in all_issues) == {
        "MANUFACTURER_DERIVED": 15,          # NVIDIA datasheets print no Manufacturer row
        "CATEGORY_DERIVED": 5,               # partner systems print no Device Type
        "COMPUTE_MODULE_NOT_STATED": 5,      # AI Blox, Vecow, 2 dev kits, IGX board kit
        "COMPUTE_MODULE_NOT_IN_CATALOG": 1,  # Aetina -> Jetson Orin NX 8GB
    }


def test_distributions(ids):
    assert Counter(i.manufacturer for i in ids.values()) == {
        "NVIDIA": 15, "AI Blox": 1, "Aetina": 1, "Neousys": 1, "Seeed Studio": 1, "Vecow": 1}
    assert Counter(i.category for i in ids.values()) == {MOD: 12, DK: 2, BK: 1, ES: 5}


def test_device_type_only_printed_on_nvidia(ids):
    for i in ids.values():
        if i.manufacturer == "NVIDIA":
            assert i.device_type in {"System-on-Module", "Developer Kit", "Board Kit"}
            assert i.category_source is SourceRegion.TABLE
        else:
            assert i.device_type is None and i.category_source is SourceRegion.DERIVED


@pytest.mark.parametrize("pid", sorted(PARTNER_MODULES))
def test_partner_module_relationships(ids, pid):
    rel, module, target, cands = PARTNER_MODULES[pid]
    i = ids[pid]
    assert i.module_relationship is rel
    assert i.compute_module == module
    assert i.compute_module_product_id == target
    assert i.module_family_candidates == cands
    if target:  # linked target is a genuine module from the same family
        t = ids[target]
        assert t.category is MOD and t.compute_module_family == i.compute_module_family


def test_partner_system_is_not_its_module(ids):
    """The system and its module stay separate products with separate identities."""
    seeed, nx = ids["seeed-studio-recomputer-industrial-j2012"], ids["nvidia-jetson-xavier-nx-16gb"]
    assert seeed.category is ES and nx.category is MOD
    assert seeed.manufacturer != nx.manufacturer and seeed.source_file != nx.source_file


def test_all_modules_are_is_module_and_kits_family_only(ids):
    for i in ids.values():
        if i.category is MOD:
            assert i.module_relationship is ModuleRelationship.IS_MODULE
        elif i.category in (DK, BK):
            assert i.module_relationship is ModuleRelationship.FAMILY_ONLY


# ----------------------------------------------- six reference datasheets

@pytest.mark.parametrize(
    "pid,field,page,row,value",
    [
        ("nvidia-jetson-agx-orin-64gb", "device_type", 1, 11, "System-on-Module"),
        ("nvidia-jetson-agx-orin-64gb", "compute_module_family", 1, 16, "Jetson AGX Orin"),
        ("nvidia-jetson-orin-nano-super-developer-kit", "device_type", 1, 15, "Developer Kit"),
        ("nvidia-jetson-orin-nano-super-developer-kit", "compute_module_family", 1, 21,
         "Jetson Orin Nano"),
        ("nvidia-jetson-orin-nx-16gb", "device_type", 1, 13, "System-on-Module"),
        ("aetina-aib-mn33-s1", "manufacturer", 1, 27, "Aetina"),
        ("aetina-aib-mn33-s1", "lifecycle_status", 1, 29, "Active"),
        ("aetina-aib-mn33-s1", "compute_module", 2, 12, "Jetson Orin NX 8GB"),
        ("seeed-studio-recomputer-industrial-j2012", "manufacturer", 1, 31, "Seeed Studio"),
        ("seeed-studio-recomputer-industrial-j2012", "lifecycle_status", 2, 1, "EOL"),
        ("seeed-studio-recomputer-industrial-j2012", "compute_module", 2, 16,
         "Jetson Xavier NX 16GB"),
        ("ai-blox-blox-mx1010-1", "manufacturer", 1, 20, "AI Blox"),
        ("ai-blox-blox-mx1010-1", "compute_module_family", 2, 1, "Jetson Nano"),
    ],
)
def test_reference_identity_provenance(ids, pid, field, page, row, value):
    i = ids[pid]
    prov = i.field_provenance[field]
    assert (prov.page, prov.table_row) == (page, row)
    assert getattr(i, field) == value


def test_reference_lifecycle_absent_is_not_stated(ids):
    for pid in ("nvidia-jetson-agx-orin-64gb", "nvidia-jetson-orin-nano-super-developer-kit",
                "nvidia-jetson-orin-nx-16gb", "ai-blox-blox-mx1010-1"):
        assert ids[pid].lifecycle_status is NS and ids[pid].lifecycle_source is None
        assert "lifecycle_status" not in ids[pid].field_provenance


def test_identity_deterministic(datasheets_dir):
    a = _resolve.__wrapped__(str(datasheets_dir))[0]
    b = _resolve.__wrapped__(str(datasheets_dir))[0]
    assert a == b
