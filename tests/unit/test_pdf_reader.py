import hashlib

from rapidflare_fde.ingestion.pdf_reader import TextLine, read_pdf, sha256_file, split_title_summary


def test_sha256_file(tmp_path):
    p = tmp_path / "a.bin"
    p.write_bytes(b"hello" * 100_000)
    digest, size = sha256_file(p)
    assert digest == hashlib.sha256(b"hello" * 100_000).hexdigest() and size == 500_000


def test_split_title_summary_by_font_size():
    lines = [
        TextLine("AIB-MN33-S1", 20.0),
        TextLine("Aetina Mini Series carrier board, 117 TOPS, 1x", 10.0),
        TextLine("GbE, -25 to +80", 10.0),
        TextLine("°C.", 10.0),
        TextLine("Specifications", 13.0),
    ]
    title, summary, issues = split_title_summary(lines)
    assert title == "AIB-MN33-S1"
    assert summary == "Aetina Mini Series carrier board, 117 TOPS, 1x GbE, -25 to +80 °C."
    assert issues == []


def test_heading_excluded_even_if_larger_than_summary():
    title, summary, _ = split_title_summary(
        [TextLine("Jetson Nano", 20.0), TextLine("Entry SoM.", 10.0), TextLine("Specifications", 13.0)]
    )
    assert (title, summary) == ("Jetson Nano", "Entry SoM.")


def test_multi_line_title():
    title, _, _ = split_title_summary(
        [TextLine("Jetson Orin Nano Super", 20.0), TextLine("Developer Kit", 20.0),
         TextLine("Compact dev kit.", 10.0)]
    )
    assert title == "Jetson Orin Nano Super Developer Kit"


def test_fallback_when_single_font_size():
    title, summary, issues = split_title_summary(
        [TextLine("Product X", 10.0), TextLine("Some summary.", 10.0)]
    )
    assert (title, summary) == ("Product X", "Some summary.")
    assert issues[0].code == "LAYOUT_FALLBACK_USED"


def test_no_summary():
    title, summary, _ = split_title_summary([TextLine("Only Title", 20.0), TextLine("Specifications", 13.0)])
    assert title == "Only Title" and summary is None


def test_empty_lines():
    assert split_title_summary([]) == (None, None, [])


def test_non_pdf_file_recorded_as_failure(tmp_path):
    p = tmp_path / "fake_datasheet.pdf"
    p.write_text("not a pdf")
    doc = read_pdf(p)
    assert doc.failed and doc.sha256 and doc.size_bytes == 9
    assert doc.issues[0].code == "PDF_OPEN_FAILED"
    assert doc.issues[0].effective_severity.value == "error"


def test_truncated_pdf_recorded_as_failure(tmp_path):
    p = tmp_path / "broken.pdf"
    p.write_bytes(b"%PDF-1.4\n%garbage without objects")
    doc = read_pdf(p)
    assert doc.failed and doc.issues[0].code == "PDF_OPEN_FAILED"
    assert doc.rows == []
