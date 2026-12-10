"""End-to-end CLI tests: ZIP and directory input, failures, security, exit codes."""

from __future__ import annotations

import shutil
import subprocess
import sys
import zipfile
from collections import Counter
from pathlib import Path

import pytest
from openpyxl import load_workbook

from rapidflare_fde import cli
from rapidflare_fde.cli import EXIT_FAILURE, EXIT_INPUT, EXIT_OK, EXIT_VALIDATION, main
from rapidflare_fde.ingestion.excel_writer import SHEETS

REPO = Path(__file__).resolve().parents[2]


def run(*args: str | Path) -> int:
    return main([str(a) for a in args])


def records(path: Path, sheet: str) -> list[dict]:
    ws = load_workbook(path)[sheet]
    header = [c.value for c in ws[1]]
    return [dict(zip(header, (c.value for c in r))) for r in ws.iter_rows(min_row=2)]


def assert_full_catalog(path: Path) -> None:
    wb = load_workbook(path)
    assert tuple(wb.sheetnames) == SHEETS
    assert wb["Products"].max_row - 1 == 20
    assert wb["Specifications"].max_row - 1 == 480
    sev = Counter(r["severity"] for r in records(path, "Issues"))
    assert (sev["error"], sev["warning"], sev["info"]) == (0, 1, 40)


# ------------------------------------------------------------------ happy paths

def test_zip_input(datasheets_zip, tmp_path, caplog):
    out = tmp_path / "zip.xlsx"
    code = run("--input", datasheets_zip, "--output", out, "--extract-dir", tmp_path / "x")
    assert code == EXIT_OK
    assert_full_catalog(out)
    assert len(list((tmp_path / "x").rglob("*.pdf"))) == 20


def test_directory_input(datasheets_dir, tmp_path):
    out = tmp_path / "dir.xlsx"
    assert run("--input", datasheets_dir, "--output", out) == EXIT_OK
    assert_full_catalog(out)


def test_zip_and_directory_give_same_catalog(datasheets_zip, datasheets_dir, tmp_path):
    a, b = tmp_path / "a.xlsx", tmp_path / "b.xlsx"
    assert run("--input", datasheets_zip, "--output", a, "--extract-dir", tmp_path / "x") == EXIT_OK
    assert run("--input", datasheets_dir, "--output", b) == EXIT_OK
    for sheet in SHEETS:
        assert records(a, sheet) == records(b, sheet), sheet


def test_custom_nested_output_path(datasheets_dir, tmp_path):
    out = tmp_path / "deep" / "nested" / "custom_catalog.xlsx"
    assert run("--input", datasheets_dir, "--output", out) == EXIT_OK
    assert out.is_file() and load_workbook(out).sheetnames == list(SHEETS)


def test_logs_report_progress_and_stats(datasheets_dir, tmp_path, capsys):
    run("--input", datasheets_dir, "--output", tmp_path / "o.xlsx")
    err = capsys.readouterr().err
    for needle in ["20 PDF(s) discovered", "[20/20]", "PDFs: 20 processed (19 ok, 1 with warnings, 0 failed)",
                   "specifications: 480 (table 466, summary 14)", "issues: 0 error, 1 warning, 40 info",
                   "workbook: ", "done in "]:
        assert needle in err, needle
    assert "value_raw" not in err and err.count("\n") < 40        # no spec dumps


# ------------------------------------------------------------------ per-PDF failures

@pytest.fixture
def mixed_dir(datasheets_dir, tmp_path):
    d = tmp_path / "mixed"
    d.mkdir()
    for name in ("NVIDIA_Jetson_Nano", "Vecow_EAC_2100", "Seeed_Studio_reComputer_Industrial_J2012"):
        shutil.copy(datasheets_dir / f"{name}_datasheet.pdf", d)
    (d / "Garbage_Thing_datasheet.pdf").write_bytes(b"this is not a pdf")
    real = (datasheets_dir / "NVIDIA_Jetson_TX2_datasheet.pdf").read_bytes()
    (d / "NVIDIA_Truncated_datasheet.pdf").write_bytes(real[:1500])
    return d


def test_corrupted_pdfs_isolated_and_recorded(mixed_dir, tmp_path, capsys):
    out = tmp_path / "mixed.xlsx"
    assert run("--input", mixed_dir, "--output", out) == EXIT_VALIDATION
    sources = {r["source_file"]: r for r in records(out, "Sources")}
    assert len(sources) == 5
    failed = {f for f, r in sources.items() if r["status"] == "failed"}
    assert failed == {"Garbage_Thing_datasheet.pdf", "NVIDIA_Truncated_datasheet.pdf"}
    assert all(sources[f]["error"] for f in failed)
    products = {r["product_id"] for r in records(out, "Products")}
    assert {"garbage-thing", "nvidia-truncated", "nvidia-jetson-nano"} <= products and len(products) == 5
    specs = Counter(r["product_id"] for r in records(out, "Specifications"))
    assert specs["garbage-thing"] == 0 and specs["nvidia-jetson-nano"] > 0
    open_failed = [r for r in records(out, "Issues") if r["code"] == "PDF_OPEN_FAILED"]
    assert {r["source_file"] for r in open_failed} == failed
    assert all(r["severity"] == "error" for r in open_failed)
    assert "FAILED PDF: Garbage_Thing_datasheet.pdf" in capsys.readouterr().err


# ------------------------------------------------------------------ ZIP security

@pytest.mark.parametrize("evil", ["../evil.pdf", "/tmp/evil.pdf", "datasheets/../../evil.pdf"])
def test_zip_traversal_rejected_with_exit_1(datasheets_dir, tmp_path, evil):
    z = tmp_path / "evil.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.write(datasheets_dir / "NVIDIA_Jetson_Nano_datasheet.pdf", "datasheets/ok.pdf")
        zf.writestr(evil, b"%PDF-1.4 evil")
    extract = tmp_path / "x"
    out = tmp_path / "o.xlsx"
    assert run("--input", z, "--output", out, "--extract-dir", extract) == EXIT_INPUT
    assert not out.exists()
    assert not (tmp_path / "evil.pdf").exists()
    assert not list(extract.rglob("*.pdf")) if extract.exists() else True


def test_zip_with_nested_archive_processes_pdfs_only(datasheets_dir, tmp_path):
    z = tmp_path / "nested.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.write(datasheets_dir / "NVIDIA_Jetson_Nano_datasheet.pdf", "d/NVIDIA_Jetson_Nano_datasheet.pdf")
        zf.writestr("d/more.zip", b"PK\x03\x04 nested")
    out = tmp_path / "o.xlsx"
    assert run("--input", z, "--output", out, "--extract-dir", tmp_path / "x") == EXIT_OK
    assert [r["product_id"] for r in records(out, "Products")] == ["nvidia-jetson-nano"]
    assert not list((tmp_path / "x").rglob("*.zip"))


# ------------------------------------------------------------------ exit codes

def test_exit_1_invalid_inputs(tmp_path):
    assert run("--input", tmp_path / "missing.zip", "--output", tmp_path / "o.xlsx") == EXIT_INPUT
    (tmp_path / "notes.txt").write_text("x")
    assert run("--input", tmp_path / "notes.txt", "--output", tmp_path / "o.xlsx") == EXIT_INPUT
    (tmp_path / "empty").mkdir()
    assert run("--input", tmp_path / "empty", "--output", tmp_path / "o.xlsx") == EXIT_INPUT
    assert not (tmp_path / "o.xlsx").exists()


def test_exit_1_bad_output_extension(datasheets_dir, tmp_path):
    assert run("--input", datasheets_dir, "--output", tmp_path / "catalog.csv") == EXIT_INPUT


def test_exit_1_missing_required_argument():
    with pytest.raises(SystemExit) as exc:
        main([])
    assert exc.value.code == 2  # argparse usage error


def test_exit_3_unexpected_pipeline_failure(datasheets_dir, tmp_path, monkeypatch):
    import rapidflare_fde.ingestion.pipeline as pipeline

    def boom(_):
        raise RuntimeError("simulated crash")

    monkeypatch.setattr(pipeline, "build_catalog", boom)
    assert run("--input", datasheets_dir, "--output", tmp_path / "o.xlsx") == EXIT_FAILURE


def test_exit_3_output_not_writable(datasheets_dir, tmp_path):
    out = tmp_path / "occupied.xlsx"
    out.mkdir()                                       # a directory where the file should go
    assert run("--input", datasheets_dir, "--output", out) == EXIT_FAILURE


def test_warnings_do_not_fail(datasheets_dir, tmp_path):
    # the real catalog has 1 warning and still exits 0
    assert run("--input", datasheets_dir, "--output", tmp_path / "o.xlsx") == EXIT_OK


# ------------------------------------------------------------------ script entry point

def test_script_runs_as_subprocess(datasheets_dir, tmp_path):
    out = tmp_path / "sub.xlsx"
    proc = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "run_ingestion.py"), "--input", str(datasheets_dir),
         "--output", str(out)],
        capture_output=True, text=True, cwd=tmp_path, timeout=120,
    )
    assert proc.returncode == EXIT_OK, proc.stderr
    assert "issues: 0 error, 1 warning, 40 info" in proc.stderr
    assert_full_catalog(out)


def test_help_and_version():
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert cli.DEFAULT_OUTPUT == Path("data/output/product_catalog.xlsx")
