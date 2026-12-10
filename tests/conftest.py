import os
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
_CANDIDATES = [
    os.environ.get("DATASHEETS_DIR"),
    REPO / "data" / "extracted" / "datasheets",
    REPO.parent / "datasheets",
]


def _find_datasheets() -> Path | None:
    for c in _CANDIDATES:
        if c and Path(c).is_dir() and any(Path(c).glob("*.pdf")):
            return Path(c)
    return None


@pytest.fixture(scope="session")
def datasheets_dir() -> Path:
    d = _find_datasheets()
    if d is None:
        pytest.skip("datasheet PDFs not found; set DATASHEETS_DIR to run integration tests")
    return d


_ZIP_CANDIDATES = [
    os.environ.get("DATASHEETS_ZIP"),
    REPO / "data" / "input" / "fde-datasheets.zip",
    REPO.parent / "fde-datasheets.zip",
]


@pytest.fixture(scope="session")
def datasheets_zip() -> Path:
    for c in _ZIP_CANDIDATES:
        if c and Path(c).is_file():
            return Path(c)
    pytest.skip("fde-datasheets.zip not found; set DATASHEETS_ZIP to run ZIP end-to-end tests")
