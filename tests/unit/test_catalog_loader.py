from rapidflare_fde.catalog.catalog_loader import CellSource, _qualifiers, _split, parse_cell_comment


def test_parse_cell_comment_variants():
    assert parse_cell_comment("Source: X.pdf p.2 (table row 7)") == CellSource("X.pdf", 2, 7, "table")
    assert parse_cell_comment("Source: X.pdf p.1 (summary)") == CellSource("X.pdf", 1, None, "summary")
    assert parse_cell_comment("Source: X.pdf p.1 (title)") == CellSource("X.pdf", 1, None, "title")
    assert parse_cell_comment("Source: X.pdf: PDF metadata Title") == CellSource(note="X.pdf: PDF metadata Title")
    assert parse_cell_comment(None) is None and parse_cell_comment("") is None


def test_qualifiers_with_semicolons_inside_values():
    assert _qualifiers("precision=INT8; sparsity=sparse") == {"precision": "INT8", "sparsity": "sparse"}
    assert _qualifiers("note=part numbers mentioned in summary; may include related SKUs") == \
        {"note": "part numbers mentioned in summary; may include related SKUs"}
    assert _qualifiers(None) == {} and _qualifiers("") == {}


def test_split():
    assert _split("CE; FCC Class A") == ["CE", "FCC Class A"]
    assert _split(None) == [] and _split("") == []
