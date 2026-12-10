"""FastAPI service with injected engine and mocked OpenAI client."""

import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from rapidflare_fde.api.main import Settings, create_app
from tests.conftest import FakeClient, llm_reply

SECRET = "sk-test-SECRET-123"


def make(engine, script=(), *, key=True, **kw):
    settings = Settings(openai_api_key=SecretStr(SECRET) if key else None, openai_model="test-model")
    holder = {}

    def factory(s):
        holder["client"] = FakeClient(list(script))
        return holder["client"]

    app = create_app(settings, engine=engine, client_factory=factory if key else None, **kw)
    return TestClient(app), holder


def test_health_ok(engine):
    client, _ = make(engine)
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok" and body["catalog"]["products"] == 20
    assert body["catalog"]["specifications"] == 480
    assert body["llm"] == {"configured": True, "model": "test-model"}
    assert SECRET not in r.text


def test_health_degraded_when_catalog_missing(tmp_path):
    app = create_app(Settings(catalog_path=tmp_path / "missing.xlsx"))
    client = TestClient(app)
    body = client.get("/health").json()
    assert body["status"] == "degraded" and body["catalog"]["loaded"] is False
    r = client.post("/chat", json={"message": "hi"})
    assert r.status_code == 503 and "catalog unavailable" in r.json()["detail"]


def test_chat_success(engine):
    script = [
        llm_reply(tool_calls=[("c1", "filter_products",
                               '{"conditions": [{"attribute": "op_temp_min_c", "op": "lte", "value": -20},'
                               ' {"attribute": "poe_ports", "op": "gte", "value": 2}]}')]),
        llm_reply("Three systems match: Aetina AIB-MN33-S1, Neousys NRU-120S and Vecow EAC-2100. "
                  "AI Blox could not be checked: PoE port count is not stated."),
    ]
    client, holder = make(engine, script)
    r = client.post("/chat", json={"message": "Which systems work at -20 °C with 2+ PoE ports?"})
    assert r.status_code == 200
    body = r.json()
    assert body["grounded"] is True and body["model"] == "test-model"
    assert body["tool_calls"][0]["name"] == "filter_products" and body["tool_calls"][0]["error"] is None
    files = {s["source_file"] for s in body["sources"]}
    assert "Vecow_EAC_2100_datasheet.pdf" in files and all(s["page"] for s in body["sources"])


def test_chat_flags_ungrounded_answer(engine):
    # draft and revision both invent a price: flagged, and a warning footnote is appended
    script = [llm_reply("The Jetson Nano costs $99 and has 8 GB."),
              llm_reply("The Jetson Nano costs $99.")]
    body = make(engine, script)[0].post("/chat", json={"message": "Nano?"}).json()
    assert body["grounded"] is False and body["ungrounded_values"] == ["99"] and body["revised"] is True


def test_chat_without_api_key_is_503(engine):
    client, _ = make(engine, key=False)
    r = client.post("/chat", json={"message": "hi"})
    assert r.status_code == 503 and r.json()["detail"] == "OPENAI_API_KEY is not configured"


def test_chat_provider_failure_is_502(engine):
    client, _ = make(engine, [RuntimeError(f"401 invalid key {SECRET}")])
    r = client.post("/chat", json={"message": "hi"})
    assert r.status_code == 502 and SECRET not in r.text


@pytest.mark.parametrize("payload", [{}, {"message": ""}, {"message": "x" * 4001},
                                     {"message": "hi", "history": [{"role": "system", "content": "x"}]}])
def test_chat_validation_errors(engine, payload):
    assert make(engine)[0].post("/chat", json=payload).status_code == 422


def test_products_endpoints(engine):
    client, _ = make(engine)
    r = client.get("/products", params={"q": "AGX Orin"})
    assert r.status_code == 200 and r.json()["status"] == "ambiguous"
    r = client.get("/products/nvidia-jetson-orin-nx-16gb")
    assert r.status_code == 200
    specs = r.json()["specifications"]
    assert len(specs) == 21 and all(s["source"]["page"] == 1 for s in specs)
    r = client.get("/products/raspberry-pi")
    assert r.status_code == 404 and r.json()["detail"]["status"] == "not_found"
    assert client.get("/products").status_code == 422


def test_openapi_docs_available(engine):
    client, _ = make(engine)
    assert client.get("/docs").status_code == 200
    paths = client.get("/openapi.json").json()["paths"]
    assert {"/health", "/chat", "/products", "/products/{product_id}"} <= set(paths)


def test_logs_do_not_contain_api_key_or_message(engine, caplog):
    script = [llm_reply("No data.")]
    client, _ = make(engine, script)
    with caplog.at_level(logging.INFO):
        client.post("/chat", json={"message": "my private question about Nano"},
                    headers={"Authorization": f"Bearer {SECRET}"})
    text = caplog.text
    assert "POST /chat -> 200" in text
    assert SECRET not in text and "private question" not in text


def test_settings_from_env(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    monkeypatch.setenv("OPENAI_MODEL", "gpt-x")
    monkeypatch.setenv("CATALOG_PATH", "some/cat.xlsx")
    s = Settings.from_env(load_dotenv_file=False)
    assert s.openai_api_key.get_secret_value() == SECRET and s.openai_model == "gpt-x"
    assert s.catalog_path == Path("some/cat.xlsx") and SECRET not in repr(s)
    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.delenv("OPENAI_MODEL")
    assert Settings.from_env(load_dotenv_file=False).openai_api_key is None
    assert Settings.from_env(load_dotenv_file=False).openai_model == "gpt-4o-mini"
