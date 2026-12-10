from rapidflare_fde.ingestion.table_extractor import (
    RawRow,
    is_header,
    merge_continuations,
    rows_from_table,
)

HDR = ["Spec type", "Attribute", "Value"]


def test_is_header_tolerant():
    assert is_header(HDR)
    assert is_header(["SPEC TYPE ", "attribute", "Value\n"])
    assert not is_header(["Power", "Power Envelope", "15–40 W"])


def test_header_skipped_and_rows_numbered():
    rows, issues = rows_from_table(1, [HDR, ["Power", "Power Envelope", "15–40 W"],
                                       ["Memory", "Memory", "32 GB"]])
    assert [r.table_row for r in rows] == [1, 2]
    assert rows[0] == RawRow(1, 1, "Power", "Power Envelope", "15–40 W",
                             ("Power", "Power Envelope", "15–40 W"))
    assert not issues


def test_repeated_header_mid_table_skipped():
    rows, _ = rows_from_table(2, [HDR, ["Identity", "Lifecycle Status", "EOL"], HDR,
                                  ["Software", "SDK Support", "JetPack 4.4"]])
    assert [r.attribute for r in rows] == ["Lifecycle Status", "SDK Support"]
    assert [r.table_row for r in rows] == [1, 2]


def test_wrapped_cells_joined_raw_kept():
    raw = ["Performance", "Max AI Performance, Super mode\n(TOPS)", "117 TOPS"]
    (row,), _ = rows_from_table(2, [raw])
    assert row.attribute == "Max AI Performance, Super mode (TOPS)"
    assert row.raw_cells[1] == "Max AI Performance, Super mode\n(TOPS)"
    assert row.page == 2


def test_start_index_continues_numbering():
    rows, _ = rows_from_table(1, [["A", "B", "C"]], start_index=10)
    assert rows[0].table_row == 11


def test_none_cells_and_blank_rows():
    rows, issues = rows_from_table(1, [[None, None, None], ["", " ", ""]])
    assert rows == [] and issues == []


def test_wrong_width_reported_not_silent():
    rows, issues = rows_from_table(1, [["Power", "Power Envelope"]])
    assert rows == [] and issues[0].code == "TABLE_SHAPE_UNEXPECTED"
    assert issues[0].page == 1 and "Power Envelope" in issues[0].details["cells"]


def test_empty_value_reported():
    rows, issues = rows_from_table(1, [["Power", "Power Envelope", ""]])
    assert rows == [] and issues[0].code == "TABLE_SHAPE_UNEXPECTED"


def test_empty_attribute_reported():
    rows, issues = rows_from_table(1, [["Power", "", "15 W"]])
    assert rows == [] and issues[0].code == "TABLE_SHAPE_UNEXPECTED"


def test_empty_group_kept_with_warning():
    rows, issues = rows_from_table(1, [["", "Memory", "8 GB"]])
    assert rows[0].attribute == "Memory" and issues[0].code == "TABLE_SHAPE_UNEXPECTED"


def test_continuation_merged_with_first_page_provenance():
    p1, _ = rows_from_table(1, [["Mechanical", "Vibration Rating", "MIL-STD-810G, Method 514.7,"]])
    p2, _ = rows_from_table(2, [HDR, [None, None, "Category 4"], ["Memory", "Memory", "8 GB"]])
    merged, issues = merge_continuations(p1 + p2)
    assert len(merged) == 2
    assert merged[0].value == "MIL-STD-810G, Method 514.7, Category 4"
    assert merged[0].page == 1 and merged[0].table_row == 1
    assert issues[0].code == "ROW_SPLIT_ACROSS_PAGES"


def test_orphan_continuation_reported():
    rows, _ = rows_from_table(2, [[None, None, "dangling"]])
    merged, issues = merge_continuations(rows)
    assert merged == [] and issues[0].code == "TABLE_SHAPE_UNEXPECTED"
