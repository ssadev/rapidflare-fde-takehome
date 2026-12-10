"""FastAPI service for the catalog assistant.

Run:  uvicorn rapidflare_fde.api.main:app --reload       (Swagger UI at /docs)

Configuration (environment or .env):
    OPENAI_API_KEY   required for /chat
    OPENAI_MODEL     default: gpt-4o-mini
    CATALOG_PATH     default: data/output/product_catalog.xlsx

Endpoints:
    GET  /health                 service + catalog + LLM configuration status
    POST /chat                   natural-language question -> grounded answer with sources
    GET  /products?q=...         deterministic name resolution (no LLM)
    GET  /products/{product_id}  deterministic product detail with provenance (no LLM)
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any, Callable, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from pydantic import BaseModel, Field, SecretStr

from rapidflare_fde import __version__
from rapidflare_fde.agent.assistant import AssistantError, CatalogAssistant, ChatClient
from rapidflare_fde.catalog.catalog_loader import CatalogLoadError, load_catalog
from rapidflare_fde.catalog.query_engine import CatalogQueryEngine, ProductDetail, Resolution

log = logging.getLogger("rapidflare_fde.api")

DEFAULT_MODEL = "gpt-4o-mini"
DEFAULT_CATALOG = Path("data/output/product_catalog.xlsx")


# ======================================================================= settings

class Settings(BaseModel):
    openai_api_key: SecretStr | None = None        # never logged or returned
    openai_model: str = DEFAULT_MODEL
    catalog_path: Path = DEFAULT_CATALOG
    request_timeout_s: float = 60.0

    @classmethod
    def from_env(cls, load_dotenv_file: bool = True) -> Settings:
        if load_dotenv_file:
            from dotenv import load_dotenv
            load_dotenv()
        key = os.environ.get("OPENAI_API_KEY", "").strip()
        return cls(
            openai_api_key=SecretStr(key) if key else None,
            openai_model=os.environ.get("OPENAI_MODEL", "").strip() or DEFAULT_MODEL,
            catalog_path=Path(os.environ.get("CATALOG_PATH", "").strip() or DEFAULT_CATALOG),
        )


# ======================================================================= API models

class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=8000)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000,
                         examples=["Which systems run below -20 °C and have at least 2 PoE ports?"])
    history: list[ChatTurn] = Field(default_factory=list, max_length=20)


class ToolCallOut(BaseModel):
    name: str
    arguments: str
    error: str | None = None


class SourceOut(BaseModel):
    source_file: str
    page: int | None = None
    table_row: int | None = None
    region: str | None = None


class ChatResponse(BaseModel):
    answer: str
    grounded: bool = Field(description="False if the answer contains numbers or product claims "
                                       "not supported by that product's tool results")
    ungrounded_values: list[str] = Field(default_factory=list)
    unsupported_claims: list[dict[str, str]] = Field(
        default_factory=list, description="Claims not supported for the product they refer to")
    omitted_values: list[dict[str, Any]] = Field(
        default_factory=list, description="Requested values returned by tools but missing from the "
                                          "answer (appended as a footnote)")
    revised: bool = Field(False, description="True if the draft failed the check and was rewritten")
    tool_calls: list[ToolCallOut]
    sources: list[SourceOut]
    model: str


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    version: str
    catalog: dict[str, Any]
    llm: dict[str, Any]


# ======================================================================= app factory

def create_app(
    settings: Settings | None = None,
    *,
    engine: CatalogQueryEngine | None = None,
    client_factory: Callable[[Settings], ChatClient] | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    state: dict[str, Any] = {"engine": engine, "catalog_error": None, "client": None}
    if engine is None:
        try:
            state["engine"] = CatalogQueryEngine(load_catalog(settings.catalog_path))
        except CatalogLoadError as exc:
            state["catalog_error"] = str(exc)
            log.error("catalog unavailable: %s", exc)

    def default_client_factory(s: Settings) -> ChatClient:
        from openai import OpenAI
        return OpenAI(api_key=s.openai_api_key.get_secret_value(),  # type: ignore[union-attr]
                      timeout=s.request_timeout_s)

    make_client = client_factory or default_client_factory

    app = FastAPI(
        title="Rapidflare catalog assistant",
        version=__version__,
        description="Answers product questions from the ingested datasheet catalog. "
                    "Every value comes from deterministic catalog queries with PDF/page provenance.",
    )

    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        start = time.perf_counter()
        response = await call_next(request)
        # method, path and status only: no headers (Authorization) and no bodies
        log.info("%s %s -> %d (%.0f ms)", request.method, request.url.path, response.status_code,
                 (time.perf_counter() - start) * 1000)
        return response

    def require_engine() -> CatalogQueryEngine:
        if state["engine"] is None:
            raise HTTPException(503, detail=f"catalog unavailable: {state['catalog_error']}")
        return state["engine"]

    @app.get("/health", response_model=HealthResponse, tags=["service"])
    def health() -> HealthResponse:
        eng = state["engine"]
        catalog = ({"path": str(settings.catalog_path), "loaded": True,
                    "products": len(eng.rows), "specifications": len(eng.catalog.specs)}
                   if eng else {"path": str(settings.catalog_path), "loaded": False,
                                "error": state["catalog_error"]})
        return HealthResponse(
            status="ok" if eng else "degraded", version=__version__, catalog=catalog,
            llm={"configured": settings.openai_api_key is not None or client_factory is not None,
                 "model": settings.openai_model},
        )

    @app.post("/chat", response_model=ChatResponse, tags=["assistant"],
              responses={502: {"description": "LLM provider error"},
                         503: {"description": "Catalog or LLM not configured"}})
    def chat(req: ChatRequest) -> ChatResponse:
        eng = require_engine()
        if client_factory is None and settings.openai_api_key is None:
            raise HTTPException(503, detail="OPENAI_API_KEY is not configured")
        if state["client"] is None:
            state["client"] = make_client(settings)
        assistant = CatalogAssistant(state["client"], eng, settings.openai_model)
        log.info("chat request: %d chars, %d history turns", len(req.message), len(req.history))
        try:
            reply = assistant.chat(req.message, [t.model_dump() for t in req.history])
        except AssistantError as exc:
            log.warning("assistant error: %s", exc)
            raise HTTPException(502, detail=str(exc)) from exc
        return ChatResponse(
            answer=reply.answer, grounded=reply.grounded, ungrounded_values=reply.ungrounded_values,
            unsupported_claims=reply.unsupported_claims, omitted_values=reply.omitted_values,
            revised=reply.revised,
            tool_calls=[ToolCallOut(name=t.name, arguments=t.arguments, error=t.error)
                        for t in reply.tool_calls],
            sources=[SourceOut(**s) for s in reply.sources], model=settings.openai_model,
        )

    @app.get("/products", response_model=Resolution, tags=["catalog"])
    def find_products(q: str = Query(min_length=1, description="Product name or partial name")) -> Resolution:
        return require_engine().find_products(q)

    @app.get("/products/{product_id}", response_model=ProductDetail,
             response_model_exclude_none=True, tags=["catalog"])
    def get_product(product_id: str) -> ProductDetail:
        detail = require_engine().get_product(product_id)
        if detail.resolution.status != "matched":
            raise HTTPException(404, detail=detail.resolution.model_dump(exclude_none=True))
        return detail

    return app


def __getattr__(name: str) -> Any:
    """Lazy ``app`` for ``uvicorn rapidflare_fde.api.main:app`` without import side effects."""
    if name == "app":
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s %(message)s")
        globals()["app"] = create_app()
        return globals()["app"]
    raise AttributeError(name)
