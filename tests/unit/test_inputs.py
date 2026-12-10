"""Safe ZIP extraction and PDF discovery (synthetic archives; no real PDFs needed)."""

import stat
import zipfile
from pathlib import Path

import pytest

from rapidflare_fde.ingestion import inputs
from rapidflare_fde.ingestion.inputs import (
    InputError,
    discover_pdfs,
    resolve_inputs,
    safe_extract_zip,
)

PDF = b"%PDF-1.4 fake"


def make_zip(path: Path, members: list[tuple[str, bytes] | zipfile.ZipInfo | tuple[zipfile.ZipInfo, bytes]]):
    with zipfile.ZipFile(path, "w") as zf:
        for m in members:
            if isinstance(m, tuple) and isinstance(m[0], zipfile.ZipInfo):
                zf.writestr(m[0], m[1])
            else:
                zf.writestr(*m)
    return path


def files_under(d: Path) -> list[str]:
    return sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file())


# ------------------------------------------------------------------ happy path

def test_extracts_only_pdfs_preserving_folder(tmp_path):
    z = make_zip(tmp_path / "a.zip", [("datasheets/B_datasheet.pdf", PDF), ("datasheets/A_datasheet.pdf", PDF),
                                      ("datasheets/readme.txt", b"x"), ("__MACOSX/._A.pdf", b"x"),
                                      ("datasheets/.DS_Store", b"x")])
    report = safe_extract_zip(z, tmp_path / "out")
    assert [p.name for p in report.pdfs] == ["A_datasheet.pdf", "B_datasheet.pdf"]
    assert files_under(tmp_path / "out") == ["datasheets/A_datasheet.pdf", "datasheets/B_datasheet.pdf"]
    assert (tmp_path / "out/datasheets/A_datasheet.pdf").read_bytes() == PDF
    assert {r for _, r in report.skipped} == {"not a PDF", "OS metadata / hidden file"}


def test_nested_archive_skipped_not_extracted(tmp_path):
    inner = make_zip(tmp_path / "inner.zip", [("evil.pdf", PDF)])
    z = make_zip(tmp_path / "a.zip", [("x.pdf", PDF), ("nested/inner.zip", inner.read_bytes())])
    report = safe_extract_zip(z, tmp_path / "out")
    assert files_under(tmp_path / "out") == ["x.pdf"]
    assert ("nested/inner.zip", "nested archive not extracted") in report.skipped


# ------------------------------------------------------------------ rejected archives

@pytest.mark.parametrize(
    "name",
    ["../evil.pdf", "datasheets/../../evil.pdf", "..\\evil.pdf", "a\\..\\..\\evil.pdf",
     "/abs/evil.pdf", "\\abs\\evil.pdf", "C:\\evil.pdf", "C:evil.pdf"],
)
def test_traversal_and_absolute_paths_rejected(tmp_path, name):
    z = make_zip(tmp_path / "a.zip", [("ok.pdf", PDF), (name, PDF)])
    out = tmp_path / "out"
    with pytest.raises(InputError):
        safe_extract_zip(z, out)
    assert files_under(out) == []                          # nothing written (validate-then-write)
    assert not (tmp_path / "evil.pdf").exists()


def test_symlink_member_rejected(tmp_path):
    info = zipfile.ZipInfo("link.pdf")
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    z = make_zip(tmp_path / "a.zip", [("ok.pdf", PDF), (info, b"/etc/passwd")])
    with pytest.raises(InputError, match="symlink"):
        safe_extract_zip(z, tmp_path / "out")
    assert files_under(tmp_path / "out") == []


def test_duplicate_member_paths_rejected(tmp_path):
    z = make_zip(tmp_path / "a.zip", [("A.pdf", PDF), ("a.PDF", PDF)])
    with pytest.raises(InputError, match="duplicate"):
        safe_extract_zip(z, tmp_path / "out")


def test_size_limits(tmp_path, monkeypatch):
    z = make_zip(tmp_path / "a.zip", [("big.pdf", b"%PDF" + b"0" * 5000)])
    monkeypatch.setattr(inputs, "MAX_MEMBER_BYTES", 1000)
    with pytest.raises(InputError, match="too large"):
        safe_extract_zip(z, tmp_path / "out")
    monkeypatch.setattr(inputs, "MAX_MEMBER_BYTES", 10**9)
    monkeypatch.setattr(inputs, "MAX_TOTAL_BYTES", 1000)
    with pytest.raises(InputError, match="expands"):
        safe_extract_zip(z, tmp_path / "out")


def test_existing_symlink_at_target_not_followed(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    (out / "x.pdf").symlink_to(victim)
    z = make_zip(tmp_path / "a.zip", [("x.pdf", PDF)])
    with pytest.raises(InputError):
        safe_extract_zip(z, out)
    assert victim.read_text() == "keep"


def test_not_a_zip(tmp_path):
    p = tmp_path / "a.zip"
    p.write_text("nope")
    with pytest.raises(InputError):
        safe_extract_zip(p, tmp_path / "out")


# ------------------------------------------------------------------ discovery

def test_discover_pdfs(tmp_path):
    for name in ["b.pdf", "A.PDF", ".hidden.pdf", "notes.txt"]:
        (tmp_path / name).write_bytes(PDF)
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "deep.pdf").write_bytes(PDF)
    (tmp_path / "link.pdf").symlink_to(tmp_path / "b.pdf")
    assert [p.name for p in discover_pdfs(tmp_path)] == ["A.PDF", "b.pdf"]


def test_resolve_inputs_errors(tmp_path):
    with pytest.raises(InputError, match="does not exist"):
        resolve_inputs(tmp_path / "missing", tmp_path / "x")
    (tmp_path / "file.txt").write_text("x")
    with pytest.raises(InputError, match="ZIP archive or a directory"):
        resolve_inputs(tmp_path / "file.txt", tmp_path / "x")
    (tmp_path / "empty").mkdir()
    with pytest.raises(InputError, match="no PDF"):
        resolve_inputs(tmp_path / "empty", tmp_path / "x")
    z = make_zip(tmp_path / "nopdf.zip", [("readme.txt", b"x")])
    with pytest.raises(InputError, match="no PDF"):
        resolve_inputs(z, tmp_path / "x")
