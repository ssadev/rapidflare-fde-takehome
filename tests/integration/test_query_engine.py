"""Deterministic query engine over the committed catalog workbook."""

from __future__ import annotations

from pathlib import Path

import pytest

from rapidflare_fde.catalog.catalog_loader import load_catalog
from rapidflare_fde.catalog.query_engine import Condition


def vals(detail):
    return {v.attribute: v for v in detail.specifications}


# ---------------------------------------------------------------- product resolution

@pytest.mark.parametrize(
    "query,pid",
    [("Jetson Nano", "nvidia-jetson-nano"),                 # exact name beats partial matches
     ("nvidia-jetson-tx2", "nvidia-jetson-tx2"),
     ("NVIDIA Jetson AGX Orin 64GB", "nvidia-jetson-agx-orin-64gb"),
     ("AGX Orin 64 GB", "nvidia-jetson-agx-orin-64gb"),     # '64 GB' == '64GB'
     ("Seeed J2012", "seeed-studio-recomputer-industrial-j2012"),
     ("thor t5000", "nvidia-jetson-agx-thor-t5000"),
     ("EAC-2100", "vecow-eac-2100")],
)
def test_find_products_matched(engine, query, pid):
    r = engine.find_products(query)
    assert r.status == "matched" and r.product.product_id == pid


@pytest.mark.parametrize(
    "query,candidates",
    [("AGX Orin", {"nvidia-jetson-agx-orin-32gb", "nvidia-jetson-agx-orin-64gb",
                   "nvidia-jetson-agx-orin-industrial"}),
     ("Orin Nano", {"nvidia-jetson-orin-nano-8gb", "nvidia-jetson-orin-nano-super-developer-kit"}),
     ("T5000", {"nvidia-jetson-agx-thor-t5000", "nvidia-igx-t5000"})],
)
def test_find_products_ambiguous(engine, query, candidates):
    r = engine.find_products(query)
    assert r.status == "ambiguous" and r.product is None
    assert {c.product_id for c in r.candidates} == candidates


def test_find_products_not_found(engine):
    for q in ("Raspberry Pi 5", "", "Orin NX 8GB"):            # Orin NX 8GB is not in the catalog
        assert engine.find_products(q).status == "not_found"


# ---------------------------------------------------------------- lookup + provenance

def test_get_product_requested_attributes_with_provenance(engine):
    d = engine.get_product("Jetson AGX Orin 64GB", ["memory_gb", "ai_tops", "cuda_cores"])
    v = vals(d)
    assert (v["memory_gb"].value, v["memory_gb"].unit, v["memory_gb"].value_raw) == (64, "GB", "64 GB")
    assert v["ai_tops"].value == 275 and v["ai_tops"].qualifiers["sparsity"] == "sparse"
    assert v["cuda_cores"].value == 2048
    for x in d.specifications:
        assert x.source.source_file == "NVIDIA_Jetson_AGX_Orin_64GB_datasheet.pdf"
        assert x.source.page == 1 and x.source.table_row >= 1 and x.source.region == "table"


def test_get_product_all_specs_have_sources(engine):
    d = engine.get_product("reComputer Industrial J2012")
    assert len(d.specifications) == 51
    assert all(s.source and s.source.source_file and s.source.page for s in d.specifications)
    pages = {s.attribute: s.source.page for s in d.specifications}
    assert pages["lifecycle_status"] == 2 and pages["memory_capacity"] == 1
    assert d.product["module_relationship"] == "linked"
    assert d.product["compute_module_product_id"] == "nvidia-jetson-xavier-nx-16gb"


def test_summary_derived_values_cite_summary(engine):
    v = vals(engine.get_product("Jetson Nano", ["fp16_tflops", "cpu_type"]))
    assert v["fp16_tflops"].value == pytest.approx(0.472) and v["fp16_tflops"].source.region == "summary"
    assert v["fp16_tflops"].qualifiers["converted_from"] == "GFLOPS"
    assert v["cpu_type"].value == "4-core Cortex-A57"


def test_missing_vs_zero_vs_unknown(engine):
    d = engine.get_product("Jetson AGX Thor T5000", ["tensor_cores", "fp4_tflops", "warp_drive"])
    assert d.not_stated == ["tensor_cores"]                 # missing -> not stated, not 0
    assert vals(d)["fp4_tflops"].value == 2070
    assert d.unknown_attributes == ["warp_drive"]
    nano = vals(engine.get_product("Jetson Nano", ["tensor_cores"]))
    assert nano["tensor_cores"].value == 0                  # printed 0 stays 0


def test_boolean_absent_is_not_false(engine):
    d = engine.get_product("Jetson Nano", ["hdmi"])
    assert d.not_stated == ["has_hdmi"] and d.specifications == []


def test_ambiguous_lookup_returns_no_specs(engine):
    d = engine.get_product("AGX Orin")
    assert d.resolution.status == "ambiguous" and d.specifications == []


def test_open_issues_surface(engine):
    d = engine.get_product("Blox - MX1010-1")
    assert [i["code"] for i in d.open_issues] == ["MISSING_CORE_ATTRIBUTE"]


# ---------------------------------------------------------------- base vs Super, TOPS basis

def test_base_and_super_kept_separate(engine):
    v = vals(engine.get_product("Jetson Orin Nano 8GB",
                                ["ai_tops", "ai_tops_super", "power_max_w", "power_super_max_w",
                                 "memory_bw_gbps", "memory_bw_super_gbps"]))
    assert (v["ai_tops"].value, v["ai_tops"].mode) == (40, "base")
    assert (v["ai_tops_super"].value, v["ai_tops_super"].mode) == (67, "super")
    assert (v["power_max_w"].value, v["power_super_max_w"].value) == (15, 25)
    assert (v["memory_bw_gbps"].value, v["memory_bw_super_gbps"].value) == (68, 102)
    assert v["ai_tops_super"].qualifiers == {"precision": "INT8", "basis_source": "summary"}
    assert v["ai_tops"].qualifiers == {}                    # base basis not stated


def test_super_mode_absent_is_not_base(engine):
    d = engine.get_product("Jetson AGX Orin 64GB", ["ai_tops_super"])
    assert d.not_stated == ["ai_tops_super"]


def test_filter_with_super_mode(engine):
    r = engine.filter_products([Condition(attribute="ai_tops", op="gte", value=100, mode="super")])
    got = {m.product.product_id: m.values[0].value for m in r.matches}
    assert got == {"nvidia-jetson-agx-orin-32gb": 241, "nvidia-jetson-orin-nx-16gb": 157,
                   "aetina-aib-mn33-s1": 117}
    assert all(m.values[0].attribute == "ai_tops_super" for m in r.matches)


def test_tops_basis_note_on_compare(engine):
    c = engine.compare_products(["AGX Orin 64GB", "Thor T5000", "Neousys NRU-120S"], ["ai_tops"])
    note = next(n for n in c.notes if "like-for-like" in n)
    assert "INT8 sparse" in note and "INT8 dense" in note and "not stated" in note
    row = c.rows[0]
    assert {p: v.qualifiers.get("sparsity") for p, v in row.values.items()} == {
        "nvidia-jetson-agx-orin-64gb": "sparse", "nvidia-jetson-agx-thor-t5000": None,
        "neousys-nru-120s": "dense"}


def test_fp4_and_tops_never_merged(engine):
    c = engine.compare_products(["Thor T5000", "Jetson T4000"], ["ai_tops", "fp4_tflops"])
    rows = {r.attribute: {p: v.value for p, v in r.values.items()} for r in c.rows}
    assert rows["ai_tops"] == {"nvidia-jetson-agx-thor-t5000": 1035, "nvidia-jetson-t4000": 600}
    assert rows["fp4_tflops"] == {"nvidia-jetson-agx-thor-t5000": 2070, "nvidia-jetson-t4000": 1200}
    assert any("not comparable" in n for n in c.notes)


# ---------------------------------------------------------------- filtering

def test_filter_numeric_and_not_stated_reported(engine):
    r = engine.filter_products([{"attribute": "op_temp_min_c", "op": "lte", "value": -20},
                                {"attribute": "poe_ports", "op": "gte", "value": 2}])
    assert {m.product.product_id for m in r.matches} == {
        "aetina-aib-mn33-s1", "neousys-nru-120s", "vecow-eac-2100"}
    assert {"product_id": "ai-blox-blox-mx1010-1", "attribute": "poe_ports"} in r.not_stated
    assert r.match_count == 3 and not r.errors
    for m in r.matches:
        assert all(v.source.page for v in m.values)


def test_filter_identity_and_memory(engine):
    r = engine.filter_products([{"attribute": "category", "op": "eq", "value": "system-on-module"},
                                {"attribute": "memory", "op": "gte", "value": 64}])
    assert {m.product.product_id for m in r.matches} == {
        "nvidia-igx-t5000", "nvidia-jetson-agx-orin-64gb", "nvidia-jetson-agx-orin-industrial",
        "nvidia-jetson-agx-thor-t5000", "nvidia-jetson-t4000"}


def test_filter_lifecycle_and_manufacturer(engine):
    eol = engine.filter_products([{"attribute": "lifecycle_status", "op": "eq", "value": "EOL"}])
    assert {m.product.product_id for m in eol.matches} == {
        "nvidia-jetson-tx2", "neousys-nru-120s", "seeed-studio-recomputer-industrial-j2012"}
    assert len(eol.not_stated) == 15        # 20 - 3 EOL - 2 Active: lifecycle not stated
    partners = engine.filter_products([{"attribute": "manufacturer", "op": "ne", "value": "NVIDIA"}])
    assert partners.match_count == 5


def test_filter_text_contains_and_in(engine):
    r = engine.filter_products([{"attribute": "certifications", "op": "contains", "value": "MIL-STD"}])
    assert {m.product.product_id for m in r.matches} == {"neousys-nru-120s"}
    r = engine.filter_products([{"attribute": "gpu_architecture", "op": "in", "value": ["Volta", "Pascal"]}])
    assert r.match_count == 3


def test_filter_on_spec_only_boolean(engine):
    r = engine.filter_products([{"attribute": "has_hdmi", "op": "eq", "value": True}])
    assert r.match_count == 4 and len(r.not_stated) == 16


def test_filter_power_range_and_exists(engine):
    r = engine.filter_products([{"attribute": "power_max_w", "op": "lte", "value": 15}])
    assert {m.product.product_id for m in r.matches} == {
        "nvidia-jetson-nano", "nvidia-jetson-tx2", "nvidia-jetson-orin-nano-8gb",
        "nvidia-jetson-orin-nano-super-developer-kit"}
    r = engine.filter_products([{"attribute": "fp4_tflops", "op": "exists"}])
    assert r.match_count == 4 and r.not_stated == []


def test_filter_unknown_attribute_and_type_error(engine):
    r = engine.filter_products([{"attribute": "warp_drive", "op": "eq", "value": 1}])
    assert r.unknown_attributes == ["warp_drive"] and r.errors and r.matches == []
    r = engine.filter_products([{"attribute": "memory_type", "op": "gt", "value": 4}])
    assert r.errors and "not numeric" in r.errors[0]


# ---------------------------------------------------------------- compare

def test_compare_default_attributes_and_nulls(engine):
    c = engine.compare_products(["Seeed J2012", "Jetson Xavier NX 16GB"])
    attrs = [r.attribute for r in c.rows]
    assert "memory_gb" in attrs and "op_temp_min_c" in attrs and "module_tj_max_c" in attrs
    tj = next(r for r in c.rows if r.attribute == "module_tj_max_c")
    assert tj.values["seeed-studio-recomputer-industrial-j2012"] is None
    assert tj.values["nvidia-jetson-xavier-nx-16gb"].value == 90
    assert any("not stated" in n for n in c.notes)
    assert any("different limits" in n for n in c.notes)


def test_compare_unresolved_and_unknown(engine):
    c = engine.compare_products(["AGX Orin", "Jetson Nano"], ["memory_gb", "flux"])
    assert [p.product_id for p in c.products] == ["nvidia-jetson-nano"]
    assert c.unresolved[0].status == "ambiguous" and c.unknown_attributes == ["flux"]
    assert any("At least two" in n for n in c.notes)


# ---------------------------------------------------------------- attributes + loader

def test_list_attributes(engine):
    attrs = engine.list_attributes()
    names = {a.attribute for a in attrs}
    assert {"memory_gb", "ai_tops", "ai_tops_super", "has_hdmi", "shock_rating"} <= names
    mem = next(a for a in attrs if a.attribute == "memory_gb")
    assert (mem.unit, mem.coverage, mem.kind) == ("GB", 19, "column")
    temp = {a.attribute for a in engine.list_attributes("junction")}
    assert "module_tj_max_c" in temp and "op_temp_min_c" not in temp


def test_engine_deterministic(engine):
    q = [{"attribute": "memory_gb", "op": "gte", "value": 16}]
    assert engine.filter_products(q).model_dump() == engine.filter_products(q).model_dump()


def test_loader_round_trips_pipeline_specs(datasheets_dir, engine):
    from rapidflare_fde.ingestion.pipeline import build_catalog

    fresh = build_catalog(sorted(datasheets_dir.glob("*.pdf")))
    key = lambda d: (d["product_id"], d["attribute_key"], d["mode"], d["provenance"]["region"])  # noqa: E731
    a = sorted((s.model_dump() for s in engine.catalog.specs), key=key)
    b = sorted((s.model_dump() for s in fresh.specs), key=key)
    assert a == b


def test_loader_errors(tmp_path):
    from rapidflare_fde.catalog.catalog_loader import CatalogLoadError
    from openpyxl import Workbook

    with pytest.raises(CatalogLoadError, match="not found"):
        load_catalog(tmp_path / "missing.xlsx")
    bad = tmp_path / "bad.xlsx"
    bad.write_text("nope")
    with pytest.raises(CatalogLoadError, match="cannot open"):
        load_catalog(bad)
    wb = Workbook()
    wb.save(tmp_path / "empty.xlsx")
    with pytest.raises(CatalogLoadError, match="missing sheets"):
        load_catalog(Path(tmp_path / "empty.xlsx"))


# ---------------------------------------------------------------- regressions from live validation

def test_not_found_reports_related_products(engine):
    """Live Q5: 'Orin NX 8GB' is not a product, but Aetina names it as its compute module."""
    r = engine.find_products("Orin NX 8GB")
    assert r.status == "not_found" and r.product is None and r.candidates == []
    rel = {(x.product.product_id, x.relation) for x in r.related}
    assert ("aetina-aib-mn33-s1", "uses_as_compute_module") in rel
    assert ("nvidia-jetson-orin-nx-16gb", "similar_name") in rel
    aetina = next(x for x in r.related if x.relation == "uses_as_compute_module")
    assert "Jetson Orin NX 8GB" in aetina.detail and "not_in_catalog" in aetina.detail
    assert engine.find_products("Raspberry Pi 5").related == []


def test_attribute_groups_expand_in_lookup(engine):
    """Live Q2: 'connectivity' must expand to real fields, not become an unknown attribute."""
    d = engine.get_product("Jetson AGX Orin 64GB", ["connectivity", "memory"])
    assert d.unknown_attributes == []
    assert "ethernet_ports" in d.not_stated and "poe_ports" in d.not_stated   # modules: not stated
    got = {v.attribute: v.value for v in d.specifications}
    assert got["memory_gb"] == 64 and got["memory_bw_gbps"] == 204.8


def test_attribute_groups_in_compare_include_super_mode(engine):
    c = engine.compare_products(["Jetson AGX Orin 64GB", "Jetson AGX Orin 32GB"], ["performance", "power"])
    rows = {r.attribute: {p: (v.value if v else None) for p, v in r.values.items()} for r in c.rows}
    assert rows["ai_tops"] == {"nvidia-jetson-agx-orin-64gb": 275, "nvidia-jetson-agx-orin-32gb": 200}
    assert rows["ai_tops_super"] == {"nvidia-jetson-agx-orin-64gb": None, "nvidia-jetson-agx-orin-32gb": 241}
    assert rows["power_super_max_w"]["nvidia-jetson-agx-orin-32gb"] == 60
    assert c.unknown_attributes == []


def test_group_in_filter_without_alias_is_an_error(engine):
    r = engine.filter_products([{"attribute": "connectivity", "op": "exists"}])
    assert r.errors and "is a group" in r.errors[0] and r.matches == []
    r = engine.filter_products([{"attribute": "memory", "op": "gte", "value": 64}])   # alias still works
    assert not r.errors and r.match_count == 7      # 5 modules + IGX Orin 700 + IGX Thor DK Mini


@pytest.mark.parametrize("sym,named", [(">=", "gte"), ("<=", "lte"), (">", "gt"), ("<", "lt"),
                                       ("==", "eq"), ("=", "eq"), ("!=", "ne"), ("GTE", "gte")])
def test_operator_symbols_accepted(sym, named):
    assert Condition(attribute="poe_ports", op=sym, value=2).op == named


def test_small_ambiguity_includes_candidate_key_specs(engine):
    """Live Q1: 'Jetson Orin Nano' is ambiguous; key specs for both let the model answer for each."""
    r = engine.find_products("NVIDIA Jetson Orin Nano")
    assert r.status == "ambiguous" and set(r.candidate_key_specs) == {
        "nvidia-jetson-orin-nano-8gb", "nvidia-jetson-orin-nano-super-developer-kit"}
    kit = {v.attribute: v for v in r.candidate_key_specs["nvidia-jetson-orin-nano-super-developer-kit"]}
    assert kit["category"].value == "Developer Kit" and kit["ai_tops_super"].value == 67
    assert kit["op_temp_max_c"].value == 35 and kit["memory_gb"].source.page == 1
    assert "power_super_min_w" not in kit                      # only the curated key specs
    assert all(v.value is not None for vs in r.candidate_key_specs.values() for v in vs)


def test_large_ambiguity_has_no_candidate_specs(engine):
    many = engine.find_products("Jetson")
    assert many.status == "ambiguous" and len(many.candidates) > 3 and many.candidate_key_specs == {}


def test_base_request_also_returns_stated_super_counterpart(engine):
    """Live Q2: asking for ai_tops/power_max_w must not hide the 32GB's Super-mode values."""
    d = engine.get_product("Jetson AGX Orin 32GB", ["ai_tops", "power_max_w"])
    got = [(v.attribute, v.mode, v.value) for v in d.specifications]
    assert got == [("ai_tops", "base", 200), ("ai_tops_super", "super", 241),
                   ("power_max_w", "base", 40), ("power_super_max_w", "super", 60)]
    d64 = engine.get_product("Jetson AGX Orin 64GB", ["ai_tops"])
    assert [v.attribute for v in d64.specifications] == ["ai_tops"] and d64.not_stated == []


def test_compare_adds_super_rows_only_when_stated(engine):
    c = engine.compare_products(["Jetson AGX Orin 64GB", "Jetson AGX Orin 32GB"], ["ai_tops", "memory_gb"])
    assert [r.attribute for r in c.rows] == ["ai_tops", "ai_tops_super", "memory_gb"]
    c2 = engine.compare_products(["Thor T5000", "Jetson T4000"], ["ai_tops"])
    assert [r.attribute for r in c2.rows] == ["ai_tops"]
