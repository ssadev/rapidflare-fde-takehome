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


# ---------------------------------------------------------------- assistant fixtures

CATALOG_XLSX = REPO / "data" / "output" / "product_catalog.xlsx"


@pytest.fixture(scope="session")
def engine():
    """Query engine over the committed catalog (no PDFs or API key needed)."""
    from rapidflare_fde.catalog.catalog_loader import load_catalog
    from rapidflare_fde.catalog.query_engine import CatalogQueryEngine

    if not CATALOG_XLSX.is_file():
        pytest.skip("data/output/product_catalog.xlsx not found; run scripts/run_ingestion.py")
    return CatalogQueryEngine(load_catalog(CATALOG_XLSX))


class FakeCompletions:
    """Scripted stand-in for client.chat.completions; records every request."""

    def __init__(self, script):
        self.script = list(script)
        self.requests = []

    def create(self, **kwargs):
        import copy

        self.requests.append(copy.deepcopy(kwargs))
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeClient:
    def __init__(self, script):
        from types import SimpleNamespace

        self.completions = FakeCompletions(script)
        self.chat = SimpleNamespace(completions=self.completions)


def llm_reply(content=None, tool_calls=()):
    """Build an OpenAI-like ChatCompletion. tool_calls: [(id, name, arguments_json_str)]."""
    from types import SimpleNamespace as NS

    calls = [NS(id=i, type="function", function=NS(name=n, arguments=a)) for i, n, a in tool_calls]
    return NS(choices=[NS(message=NS(content=content, tool_calls=calls or None))])


@pytest.fixture
def fake_client():
    return FakeClient
