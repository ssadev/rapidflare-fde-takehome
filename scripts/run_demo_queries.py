#!/usr/bin/env python3
"""Run the demo questions against the live OpenAI API and record the results.

    python scripts/run_demo_queries.py                     # default 5 questions
    python scripts/run_demo_queries.py --out docs/demo --repeat 3   # consistency check

Writes ``live_validation.json`` (full tool calls, arguments, results, sources) and
``live_validation.md`` (readable summary). Requires OPENAI_API_KEY in the
environment or .env. The key is never printed or written.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

try:
    import rapidflare_fde  # noqa: F401
except ModuleNotFoundError:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rapidflare_fde.agent.assistant import AssistantError, CatalogAssistant
from rapidflare_fde.api.main import Settings
from rapidflare_fde.catalog.catalog_loader import load_catalog
from rapidflare_fde.catalog.query_engine import CatalogQueryEngine

QUESTIONS = [
    ("lookup", "Find the NVIDIA Jetson Orin Nano and summarise its key specifications."),
    ("compare", "Compare Jetson AGX Orin 64GB and Jetson AGX Orin 32GB across performance, "
                "memory, power and connectivity."),
    ("filter", "Which systems support operating temperatures of -20 °C?"),
    ("filter", "Which products have at least 2 PoE ports?"),
    ("unavailable", "Does the catalog contain an Orin NX 8GB product? If not, explain what the "
                    "catalog says."),
]


def _one(assistant: CatalogAssistant, n: int, kind: str, question: str) -> dict:
    started = time.perf_counter()
    entry: dict = {"id": n, "type": kind, "question": question}
    try:
        reply = assistant.chat(question)
        entry |= {
            "answer": reply.answer,
            "grounded": reply.grounded,
            "ungrounded_values": reply.ungrounded_values,
            "unsupported_claims": reply.unsupported_claims,
            "omitted_values": reply.omitted_values,
            "revised": reply.revised,
            "draft_answer": reply.draft_answer,
            "tool_calls": [{"name": t.name, "arguments": json.loads(t.arguments or "{}"),
                            "error": t.error, "result": t.result} for t in reply.tool_calls],
            "sources": reply.sources,
            "error": None,
        }
    except AssistantError as exc:
        entry |= {"answer": None, "grounded": None, "ungrounded_values": [], "unsupported_claims": [],
                  "omitted_values": [], "revised": False, "draft_answer": None, "tool_calls": [],
                  "sources": [], "error": str(exc)}
    entry["latency_s"] = round(time.perf_counter() - started, 2)
    return entry


def run(out_dir: Path, repeat: int = 1) -> int:
    settings = Settings.from_env()
    if settings.openai_api_key is None:
        print("OPENAI_API_KEY is not configured", file=sys.stderr)
        return 1
    secret = settings.openai_api_key.get_secret_value()
    from openai import OpenAI

    client = OpenAI(api_key=secret, timeout=settings.request_timeout_s)
    engine = CatalogQueryEngine(load_catalog(settings.catalog_path))
    assistant = CatalogAssistant(client, engine, settings.openai_model)

    runs = []
    for run_no in range(1, repeat + 1):
        results = []
        for n, (kind, question) in enumerate(QUESTIONS, 1):
            entry = _one(assistant, n, kind, question)
            results.append(entry)
            print(f"[run {run_no} q{n}] {kind}: grounded={entry['grounded']} revised={entry['revised']} "
                  f"unsupported={len(entry['unsupported_claims'])} omitted={len(entry['omitted_values'])} "
                  f"tools={[t['name'] for t in entry['tool_calls']]} error={entry['error']}", file=sys.stderr)
        runs.append({"run": run_no, "results": results})

    doc = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "model": settings.openai_model, "catalog": str(settings.catalog_path),
           "catalog_products": len(engine.rows), "catalog_specifications": len(engine.catalog.specs),
           "repeat": repeat, "results": runs[0]["results"], "runs": runs}
    text = json.dumps(doc, indent=2, ensure_ascii=False, default=str)
    md = render_markdown(doc)
    if secret in text or secret in md:          # defence in depth: never persist the key
        text, md = text.replace(secret, "[REDACTED]"), md.replace(secret, "[REDACTED]")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "live_validation.json").write_text(text + "\n", encoding="utf-8")
    (out_dir / "live_validation.md").write_text(md, encoding="utf-8")
    print(f"wrote {out_dir / 'live_validation.json'} and .md", file=sys.stderr)
    return 0 if all(r["error"] is None for run in runs for r in run["results"]) else 2


def _cite(src: dict) -> str:
    row = f", row {src['table_row']}" if src.get("table_row") else f" ({src.get('region')})"
    return f"{src['source_file']} p.{src['page']}{row}"


def render_markdown(doc: dict) -> str:
    lines = ["# Live assistant validation", "",
             f"- Model: `{doc['model']}`  ",
             f"- Catalog: `{doc['catalog']}` ({doc['catalog_products']} products, "
             f"{doc['catalog_specifications']} specifications)  ",
             f"- Run: {doc['generated_at']} · {doc.get('repeat', 1)} repetition(s)", ""]
    if doc.get("runs") and len(doc["runs"]) > 1:
        lines += ["## Consistency across runs", "",
                  "| # | Question | " + " | ".join(f"Run {r['run']}" for r in doc["runs"]) + " |",
                  "|---|---|" + "---|" * len(doc["runs"])]
        for i, q in enumerate(doc["runs"][0]["results"]):
            cells = []
            for r in doc["runs"]:
                e = r["results"][i]
                cells.append("error" if e["error"] else
                             f"grounded={e['grounded']}, revised={e['revised']}, "
                             f"tools={'+'.join(t['name'] for t in e['tool_calls'])}")
            lines.append(f"| {q['id']} | {q['question'][:50]} | " + " | ".join(cells) + " |")
        lines += ["", "Answers below are from run 1; all runs are in the JSON.", ""]
    for r in doc["results"]:
        lines += [f"## {r['id']}. {r['question']}", "",
                  f"**Type:** {r['type']} · **Grounded:** {r['grounded']} · "
                  f"**Ungrounded values:** {r['ungrounded_values'] or 'none'} · "
                  f"**Unsupported claims:** {r.get('unsupported_claims') or 'none'} · "
                  f"**Omitted values:** {r.get('omitted_values') or 'none'} · "
                  f"**Revised:** {r.get('revised')} · **Latency:** {r['latency_s']} s", ""]
        if r["error"]:
            lines += [f"**Error:** {r['error']}", ""]
            continue
        lines += ["**Tool calls**", ""]
        for t in r["tool_calls"]:
            lines.append(f"- `{t['name']}` `{json.dumps(t['arguments'], ensure_ascii=False)}`"
                         + (f" → error: {t['error']}" if t["error"] else ""))
        lines += ["", "**Answer**", "", r["answer"].strip(), "", "**Sources returned by tools**", ""]
        lines += [f"- {_cite(s)}" for s in r["sources"][:25]]
        if len(r["sources"]) > 25:
            lines.append(f"- … {len(r['sources']) - 25} more (see JSON)")
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", type=Path, default=Path("docs/demo"))
    p.add_argument("--repeat", type=int, default=1, help="run the question set N times")
    a = p.parse_args()
    sys.exit(run(a.out, a.repeat))
