"""OpenAI tool definitions and a validating dispatcher over the query engine.

The LLM only ever sees what these tools return. Arguments are validated with
Pydantic; malformed or unknown calls return a structured ``{"error": ...}``
result (so the model can correct itself) instead of raising.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field, ValidationError

from rapidflare_fde.catalog.query_engine import CatalogQueryEngine, Condition


class FindProductsArgs(BaseModel):
    query: str = Field(min_length=1)


class GetProductArgs(BaseModel):
    product: str = Field(min_length=1)
    attributes: list[str] | None = None


class FilterProductsArgs(BaseModel):
    conditions: list[Condition] = Field(min_length=1)


class CompareProductsArgs(BaseModel):
    products: list[str] = Field(min_length=2)
    attributes: list[str] | None = None


class ListAttributesArgs(BaseModel):
    query: str | None = None


_OPS = ["eq", "ne", "gt", "gte", "lt", "lte", "contains", "in", "exists", "not_exists"]

TOOLS: list[dict[str, Any]] = [
    {"type": "function", "function": {
        "name": "find_products",
        "description": "Resolve a product name (full or partial) to catalog products. Returns "
                       "matched, ambiguous (with candidates) or not_found.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "Product name, e.g. 'Orin NX 16GB'"}},
            "required": ["query"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "get_product",
        "description": "Get ONE product's identity and specifications with source PDF/page. Pass "
                       "attributes to get specific values (missing ones are reported as not_stated). "
                       "Topic words like 'performance' or 'connectivity' are accepted. For two or "
                       "more products use compare_products instead.",
        "parameters": {"type": "object", "properties": {
            "product": {"type": "string", "description": "Product name or product_id"},
            "attributes": {"type": "array", "items": {"type": "string"},
                           "description": "Optional attribute names, e.g. ['memory_gb','ai_tops']"}},
            "required": ["product"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "filter_products",
        "description": "Find products meeting ALL conditions. Products whose value is not stated "
                       "are returned separately under not_stated. Numeric ops: gt/gte/lt/lte. Text: "
                       "eq/ne/contains/in. Presence: exists/not_exists. Use mode='super' for Super-mode values.",
        "parameters": {"type": "object", "properties": {
            "conditions": {"type": "array", "minItems": 1, "items": {
                "type": "object", "properties": {
                    "attribute": {"type": "string", "description": "e.g. memory_gb, ai_tops, "
                                  "power_max_w, op_temp_min_c, category, manufacturer, has_hdmi"},
                    "op": {"type": "string", "enum": _OPS},
                    "value": {"description": "Comparison value (number, string, boolean or list for 'in')"},
                    "mode": {"type": "string", "enum": ["base", "super"]}},
                "required": ["attribute", "op"], "additionalProperties": False}}},
            "required": ["conditions"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "compare_products",
        "description": "Compare two or more products side by side. Returns per-attribute values with "
                       "sources and comparability notes. Omit attributes for a default set.",
        "parameters": {"type": "object", "properties": {
            "products": {"type": "array", "items": {"type": "string"}, "minItems": 2},
            "attributes": {"type": "array", "items": {"type": "string"}}},
            "required": ["products"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "list_attributes",
        "description": "List queryable attributes with units, meaning and coverage. Optional "
                       "search text, e.g. 'temperature'.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}},
                       "additionalProperties": False}}},
]

ToolName = Literal["find_products", "get_product", "filter_products", "compare_products",
                   "list_attributes"]


def _dump(obj: Any) -> Any:
    if isinstance(obj, BaseModel):
        return obj.model_dump(exclude_none=True)
    if isinstance(obj, list):
        return [_dump(o) for o in obj]
    return obj


def execute_tool(engine: CatalogQueryEngine, name: str, arguments: str | dict | None) -> dict[str, Any]:
    """Validate arguments, run the query, return a JSON-serialisable dict. Never raises."""
    handlers: dict[str, tuple[type[BaseModel], Callable[[Any], Any]]] = {
        "find_products": (FindProductsArgs, lambda a: engine.find_products(a.query)),
        "get_product": (GetProductArgs, lambda a: engine.get_product(a.product, a.attributes)),
        "filter_products": (FilterProductsArgs, lambda a: engine.filter_products(a.conditions)),
        "compare_products": (CompareProductsArgs,
                             lambda a: engine.compare_products(a.products, a.attributes)),
        "list_attributes": (ListAttributesArgs,
                            lambda a: {"attributes": engine.list_attributes(a.query)}),
    }
    if name not in handlers:
        return {"error": f"unknown tool {name!r}", "available_tools": sorted(handlers)}
    try:
        if isinstance(arguments, str):
            raw = json.loads(arguments) if arguments.strip() else {}   # "" = no arguments
        else:
            raw = arguments or {}
        if not isinstance(raw, dict):
            raise ValueError("arguments must be a JSON object")
    except (json.JSONDecodeError, ValueError) as exc:
        return {"error": f"malformed arguments for {name}: {exc}"}
    model, fn = handlers[name]
    try:
        args = model.model_validate(raw)
    except ValidationError as exc:
        return {"error": f"invalid arguments for {name}",
                "details": [{"loc": ".".join(map(str, e["loc"])), "msg": e["msg"]} for e in exc.errors()]}
    result = fn(args)
    if isinstance(result, dict):
        return {k: _dump(v) for k, v in result.items()}
    return _dump(result)
