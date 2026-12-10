"""Input handling: safe ZIP extraction and PDF discovery.

ZIP archives are never extracted in bulk. Every member is checked first. The whole
archive is **rejected** (``InputError``) if any member:

* has an absolute path or a drive letter (``/x.pdf``, ``C:\\x.pdf``);
* contains a ``..`` path segment, with ``/`` or ``\\`` as separator;
* is a symlink (Unix mode bits) or another special file;
* would resolve outside the extraction directory;
* duplicates another member's path (case-insensitively);
* exceeds the size limits (zip-bomb guard).

Members that are simply not datasheets are **skipped with a warning**: nested archives,
non-PDF files and OS metadata (``__MACOSX/``, ``.DS_Store``). Only ``*.pdf`` members are
written, by streaming their bytes to an explicit target path.
"""

from __future__ import annotations

import logging
import re
import stat
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

log = logging.getLogger(__name__)

MAX_MEMBERS = 2_000
MAX_MEMBER_BYTES = 100 * 1024 * 1024        # 100 MB per PDF
MAX_TOTAL_BYTES = 1024 * 1024 * 1024        # 1 GB per archive
NESTED_ARCHIVE_SUFFIXES = (".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar")
_DRIVE = re.compile(r"^[A-Za-z]:")
_CHUNK = 1 << 16


class InputError(Exception):
    """Invalid input or configuration (CLI exit code 1)."""


@dataclass
class ExtractionReport:
    pdfs: list[Path] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (member, reason)


def _member_parts(name: str) -> tuple[str, ...]:
    """Split a member name on both separators and reject unsafe forms."""
    if not name or "\x00" in name:
        raise InputError(f"unsafe ZIP member name {name!r}")
    if name.startswith(("/", "\\")) or _DRIVE.match(name):
        raise InputError(f"ZIP member has an absolute path: {name!r}")
    parts = tuple(p for p in re.split(r"[/\\]+", name) if p not in ("", "."))
    if ".." in parts:
        raise InputError(f"ZIP member escapes the extraction directory: {name!r}")
    return parts


def _is_symlink_or_special(info: zipfile.ZipInfo) -> bool:
    mode = info.external_attr >> 16
    ftype = stat.S_IFMT(mode)
    if ftype == 0:
        return False   # no file type recorded (Windows-made zips, Python writestr): regular file
    return ftype not in (stat.S_IFREG, stat.S_IFDIR)   # symlink, device, fifo, socket


def _skip_reason(parts: tuple[str, ...], info: zipfile.ZipInfo) -> str | None:
    if info.is_dir():
        return "directory"
    if parts[0] == "__MACOSX" or parts[-1].startswith("."):
        return "OS metadata / hidden file"
    lower = parts[-1].lower()
    if lower.endswith(NESTED_ARCHIVE_SUFFIXES):
        return "nested archive not extracted"
    if not lower.endswith(".pdf"):
        return "not a PDF"
    return None


def safe_extract_zip(zip_path: Path, dest: Path) -> ExtractionReport:
    """Validate every member, then write only the PDF members under ``dest``."""
    zip_path, dest = Path(zip_path), Path(dest)
    if not zipfile.is_zipfile(zip_path):
        raise InputError(f"not a valid ZIP archive: {zip_path}")
    report = ExtractionReport()
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()

    with zipfile.ZipFile(zip_path) as zf:
        infos = zf.infolist()
        if len(infos) > MAX_MEMBERS:
            raise InputError(f"ZIP has {len(infos)} members (limit {MAX_MEMBERS})")
        total = sum(i.file_size for i in infos)
        if total > MAX_TOTAL_BYTES:
            raise InputError(f"ZIP expands to {total} bytes (limit {MAX_TOTAL_BYTES})")

        # Pass 1: validate everything before writing anything.
        plan: list[tuple[zipfile.ZipInfo, Path]] = []
        seen: set[str] = set()
        for info in infos:
            parts = _member_parts(info.filename)
            if not parts:
                continue
            if _is_symlink_or_special(info):
                raise InputError(f"ZIP member is a symlink or special file: {info.filename!r}")
            key = "/".join(parts).casefold()
            if key in seen:
                raise InputError(f"duplicate ZIP member path: {info.filename!r}")
            seen.add(key)
            reason = _skip_reason(parts, info)
            if reason:
                if reason != "directory":
                    report.skipped.append((info.filename, reason))
                continue
            if info.file_size > MAX_MEMBER_BYTES:
                raise InputError(f"ZIP member too large: {info.filename!r} ({info.file_size} bytes)")
            target = root.joinpath(*parts)
            if not target.resolve().is_relative_to(root):
                raise InputError(f"ZIP member resolves outside the extraction directory: {info.filename!r}")
            plan.append((info, target))

        # Pass 2: stream each approved PDF to its explicit target.
        for info, target in plan:
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_symlink():
                raise InputError(f"refusing to overwrite symlink at {target}")
            written = 0
            with zf.open(info) as src, target.open("wb") as out:
                while chunk := src.read(_CHUNK):
                    written += len(chunk)
                    if written > MAX_MEMBER_BYTES:
                        raise InputError(f"ZIP member exceeds size limit while extracting: {info.filename!r}")
                    out.write(chunk)
            report.pdfs.append(target)

    for name, reason in report.skipped:
        log.warning("skipped ZIP member %s (%s)", name, reason)
    report.pdfs.sort(key=lambda p: p.name)
    return report


def discover_pdfs(directory: Path) -> list[Path]:
    """PDF files directly inside ``directory`` (not recursive), sorted by name.

    Hidden files and symlinks are skipped (with a warning for symlinks).
    """
    directory = Path(directory)
    if not directory.is_dir():
        raise InputError(f"not a directory: {directory}")
    pdfs = []
    for p in sorted(directory.iterdir(), key=lambda p: p.name):
        if p.name.startswith(".") or p.suffix.lower() != ".pdf":
            continue
        if p.is_symlink():
            log.warning("skipped symlink %s", p)
            continue
        if p.is_file():
            pdfs.append(p)
    return pdfs


def resolve_inputs(input_path: Path, extract_dir: Path) -> list[Path]:
    """Return the PDFs to process for a ZIP archive or a directory."""
    input_path = Path(input_path)
    if not input_path.exists():
        raise InputError(f"input does not exist: {input_path}")
    if input_path.is_dir():
        pdfs = discover_pdfs(input_path)
        source = f"directory {input_path}"
    elif input_path.is_file() and zipfile.is_zipfile(input_path):
        report = safe_extract_zip(input_path, extract_dir)
        pdfs = report.pdfs
        source = f"ZIP {input_path} (extracted to {extract_dir})"
    else:
        raise InputError(f"input must be a ZIP archive or a directory of PDFs: {input_path}")
    if not pdfs:
        raise InputError(f"no PDF files found in {source}")
    log.info("input: %s -> %d PDF(s) discovered", source, len(pdfs))
    return pdfs
