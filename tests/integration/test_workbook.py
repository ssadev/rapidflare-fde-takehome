"""End-to-end: 20 real datasheets -> six-sheet workbook, reopened with openpyxl."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import pytest
from openpyxl import load_workbook

from rapidflare_fde.ingestion.attribute_registry import REGISTRY
from rapidflare_fde.ingestion.excel_writer import (
    ATTRIBUTE_COLUMNS,
    ISSUE_COLUMNS,
    SHEETS,
    SOURCE_COLUMNS,
    SPEC_COLUMNS,
    write_workbook,
)
from rapidflare_fde.ingestion.pipeline import build_catalog
from rapidflare_fde.ingestion.products_view import PRODUCT_COLUMNS, registry_column_map

CITE = re.compile(r"^Source: (?P<file>.+?) p\.(?P<page>\d+) \((?:table row (?P<row>\d+)|summary)\)$")


@pytest.fixture(scope="module")
def catalog(datasheets_dir):
    return build_catalog(sorted(datasheets_dir.glob("*.pdf")))


@pytest.fixture(scope="module")
def wb_path(catalog, tmp_path_factory):
    return write_workbook(catalog, tmp_path_factory.mktemp("wb") / "product_catalog.xlsx")


@pytest.fixture(scope="module")
def wb(wb_path):
    return load_workbook(wb_path)


def records(ws):
    header = [c.value for c in ws[1]]
    return [dict(zip(header, (c.value for c in row))) for row in ws.iter_rows(min_row=2)]


def products(wb):
    return {r["product_id"]: r for r in records(wb["Products"])}


# ---------------------------------------------------------------- structure

def test_six_sheets_in_order(wb):
    assert tuple(wb.sheetnames) == SHEETS


@pytest.mark.parametrize("sheet,cols", [("Products", PRODUCT_COLUMNS), ("Specifications", SPEC_COLUMNS),
                                        ("Attributes", ATTRIBUTE_COLUMNS), ("Sources", SOURCE_COLUMNS),
                                        ("Issues", ISSUE_COLUMNS)])
def test_column_names_and_order(wb, sheet, cols):
    assert [c.value for c in wb[sheet][1]] == cols


def test_row_counts(wb, catalog):
    assert wb["Products"].max_row - 1 == 20
    assert wb["Specifications"].max_row - 1 == 480
    assert wb["Sources"].max_row - 1 == 20
    assert wb["Issues"].max_row - 1 == len(catalog.issues) == 41
    assert wb["Attributes"].max_row - 1 == len(REGISTRY)


def test_no_duplicate_product_ids(wb):
    ids = [r["product_id"] for r in records(wb["Products"])]
    assert len(ids) == len(set(ids)) == 20
    assert set(ids) == {r["product_id"] for r in records(wb["Sources"])}
    assert set(ids) == {r["product_id"] for r in records(wb["Specifications"])}


def test_issue_severity_counts(wb):
    assert Counter(r["severity"] for r in records(wb["Issues"])) == {"warning": 1, "info": 40}
    assert {r["status"] for r in records(wb["Sources"])} == {"ok", "warning"}


# ---------------------------------------------------------------- values

def test_numeric_cells_are_numeric(wb):
    ws = wb["Products"]
    numeric_cols = {c for c, (k, _, _) in registry_column_map().items()
                    if REGISTRY[k].value_type.value in ("integer", "number", "range")}
    idx = {c.value: i for i, c in enumerate(ws[1])}
    seen = 0
    for row in ws.iter_rows(min_row=2):
        for col in numeric_cols:
            cell = row[idx[col]]
            if cell.value is not None:
                assert cell.data_type == "n" and isinstance(cell.value, int | float), (col, cell.value)
                seen += 1
    assert seen > 200
    for r in records(wb["Specifications"]):
        assert r["page"] >= 1 and isinstance(r["page"], int)
        if r["value_num"] is not None:
            assert isinstance(r["value_num"], int | float)


def test_ints_stay_ints(wb):
    p = products(wb)
    assert p["nvidia-jetson-agx-orin-32gb"]["cuda_cores"] == 1792
    assert isinstance(p["nvidia-jetson-agx-orin-32gb"]["cuda_cores"], int)
    assert isinstance(p["nvidia-jetson-agx-thor-t5000"]["power_max_w"], int)


def test_missing_values_blank_not_zero(wb):
    p = products(wb)
    thor = p["nvidia-jetson-agx-thor-t5000"]
    assert thor["tensor_cores"] is None and thor["nvdla_engines"] is None   # not printed
    assert p["nvidia-jetson-nano"]["tensor_cores"] == 0                    # printed 0
    assert p["ai-blox-blox-mx1010-1"]["memory_gb"] is None
    assert p["ai-blox-blox-mx1010-1"]["poe_ports"] is None                 # PoE=Yes, no count
    assert p["nvidia-jetson-agx-orin-64gb"]["lifecycle_status"] is None    # not stated
    for r in records(wb["Specifications"]):
        assert r["value_raw"] not in (None, "")


def test_base_super_separation(wb):
    p = products(wb)
    nano = p["nvidia-jetson-orin-nano-8gb"]
    assert (nano["ai_tops"], nano["ai_tops_super"]) == (40, 67)
    assert (nano["memory_bw_gbps"], nano["memory_bw_super_gbps"]) == (68, 102)
    assert (nano["power_max_w"], nano["power_super_max_w"]) == (15, 25)
    assert nano["fp32_tflops"] is None and nano["fp32_tflops_super"] == 2.1
    agx64 = p["nvidia-jetson-agx-orin-64gb"]
    assert agx64["ai_tops"] == 275 and agx64["ai_tops_super"] is None
    modes = Counter(r["mode"] for r in records(wb["Specifications"]))
    assert modes == {"base": 464, "super": 16}   # 3 bandwidth + 5 TOPS + 4 FP32 + 4 power


def test_metric_families_kept_apart(wb):
    thor = products(wb)["nvidia-jetson-agx-thor-t5000"]
    assert (thor["ai_tops"], thor["fp4_tflops"], thor["fp32_tflops"]) == (1035, 2070, 8.064)
    assert thor["ai_tops_basis"] is None


def test_module_vs_system_columns(wb):
    p = products(wb)
    seeed, nx = p["seeed-studio-recomputer-industrial-j2012"], p["nvidia-jetson-xavier-nx-16gb"]
    assert (seeed["category"], nx["category"]) == ("Edge AI System", "System-on-Module")
    assert seeed["op_temp_min_c"] == -20 and seeed["module_tj_max_c"] is None
    assert nx["module_tj_max_c"] == 90 and nx["op_temp_min_c"] is None
    assert seeed["compute_module_product_id"] == "nvidia-jetson-xavier-nx-16gb"
    assert seeed["module_relationship"] == "linked"


# ---------------------------------------------------------------- comments + provenance

def test_every_populated_products_cell_has_source_comment(wb):
    ws = wb["Products"]
    n = 0
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            assert (cell.value is None) == (cell.comment is None), cell.coordinate
            if cell.comment:
                assert cell.comment.text.startswith("Source: ")
                n += 1
    assert n > 600
    assert all(c.comment is not None for c in ws[1])            # header descriptions


def test_products_cells_match_their_cited_specification(wb):
    """Each spec-cited Products cell equals the Specifications row its comment points to."""
    spec_by_loc = {}
    for r in records(wb["Specifications"]):
        loc = (r["product_id"], r["source_file"], r["page"], r["table_row"], r["source_region"],
               r["attribute_key"], r["mode"])
        spec_by_loc[loc] = r
    col_map = registry_column_map()
    ws = wb["Products"]
    header = [c.value for c in ws[1]]
    checked = 0
    for row in ws.iter_rows(min_row=2):
        pid = row[0].value
        for col, cell in zip(header, row):
            if col not in col_map or cell.comment is None:
                continue
            m = CITE.match(cell.comment.text)
            assert m, cell.comment.text
            key, mode, bound = col_map[col]
            region = "table" if m["row"] else "summary"
            row_no = int(m["row"]) if m["row"] else None
            spec = spec_by_loc[(pid, m["file"], int(m["page"]), row_no, region, key, mode.value)]
            expected = {"min": spec["value_min"], "max": spec["value_max"]}.get(bound) if bound else (
                spec["value_num"] if spec["value_num"] is not None else
                spec["value_text"] if spec["value_text"] is not None else
                spec["value_list"] if spec["value_list"] is not None else spec["value_raw"])
            assert cell.value == expected, (pid, col)
            checked += 1
    assert checked == 403


def test_specifications_full_provenance(wb, catalog):
    rows = records(wb["Specifications"])
    assert len(rows) == 480
    for r in rows:
        assert r["source_file"].endswith(".pdf") and r["page"] >= 1 and r["method"]
        if r["source_region"] == "table":
            assert r["table_row"] >= 1 and r["method"] == "pdfplumber.table"
        else:
            assert r["source_region"] == "summary" and r["table_row"] is None
            assert r["method"].startswith("regex:S")
    assert Counter(r["source_region"] for r in rows) == {"table": 466, "summary": 14}
    # exact round-trip of identifying fields against the in-memory specs
    mem = sorted((s.product_id, s.attribute_key, s.mode.value, s.value_raw, s.provenance.page,
                  s.provenance.table_row) for s in catalog.specs)
    xl = sorted((r["product_id"], r["attribute_key"], r["mode"], r["value_raw"], r["page"],
                 r["table_row"]) for r in rows)
    assert mem == xl


# ---------------------------------------------------------------- determinism

def logical_content(path: Path) -> dict:
    wb = load_workbook(path)
    out = {"sheets": wb.sheetnames}
    for ws in wb:
        out[ws.title] = {
            "cells": [[(c.value, c.data_type) for c in row] for row in ws.iter_rows()],
            "comments": [(c.coordinate, c.comment.text) for row in ws.iter_rows() for c in row
                         if c.comment],
            "freeze": ws.freeze_panes,
            "filter": ws.auto_filter.ref,
            "widths": {k: v.width for k, v in sorted(ws.column_dimensions.items())},
            "header_style": [(c.font.bold, c.fill.fgColor.rgb) for c in ws[1]],
            "fills": [c.fill.fgColor.rgb for row in ws.iter_rows() for c in row],
        }
    return out


def test_repeated_generation_is_identical(datasheets_dir, wb_path, tmp_path):
    again = write_workbook(build_catalog(sorted(datasheets_dir.glob("*.pdf"))), tmp_path / "again.xlsx")
    assert logical_content(wb_path) == logical_content(again)


def test_no_formulas(wb):
    for ws in wb:
        for row in ws.iter_rows():
            for c in row:
                assert c.data_type != "f", (ws.title, c.coordinate)
