"""Catalog assistant: OpenAI tool-calling loop over the deterministic query engine.

The model chooses tools and explains results. Every catalog value comes from
``execute_tool``. A deterministic **grounding check** compares every number in the final
answer against the numbers present in the tool results and the user's messages; anything
else is reported as ``ungrounded_values`` and the answer is flagged.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from rapidflare_fde.agent.grounding import GroundingChecker, footnote, revision_request
from rapidflare_fde.agent.prompts import SYSTEM_PROMPT
from rapidflare_fde.agent.tools import TOOLS, execute_tool
from rapidflare_fde.catalog.query_engine import CatalogQueryEngine

log = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 6
# Small integers are allowed without grounding (list numbering, "two products", "Super mode 1").
FREE_NUMBERS = {float(n) for n in range(0, 11)}
_NUM = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")


class ChatClient(Protocol):  # the subset of openai.OpenAI we use (eases mocking)
    chat: Any


class AssistantError(Exception):
    """The LLM provider failed or the conversation could not be completed."""


@dataclass
class ToolCallRecord:
    name: str
    arguments: str
    result: dict[str, Any]
    error: str | None = None


@dataclass
class AssistantReply:
    answer: str
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    sources: list[dict[str, Any]] = field(default_factory=list)
    grounded: bool = True
    ungrounded_values: list[str] = field(default_factory=list)
    unsupported_claims: list[dict[str, str]] = field(default_factory=list)
    omitted_values: list[dict[str, Any]] = field(default_factory=list)
    revised: bool = False
    draft_answer: str | None = None      # first answer, kept when a revision happened


# ------------------------------------------------------------------ grounding

def _numbers_in_text(text: str) -> set[float]:
    out = set()
    for m in _NUM.findall(text or ""):
        s = m.replace(",", "")
        try:
            out.add(float(s))
            out.add(abs(float(s)))
        except ValueError:
            continue
    return out


def _numbers_in_obj(obj: Any, acc: set[float]) -> set[float]:
    if isinstance(obj, bool) or obj is None:
        return acc
    if isinstance(obj, int | float):
        acc.update({float(obj), abs(float(obj))})
    elif isinstance(obj, str):
        acc |= _numbers_in_text(obj)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            _numbers_in_obj(k, acc)
            _numbers_in_obj(v, acc)
    elif isinstance(obj, list | tuple):
        for v in obj:
            _numbers_in_obj(v, acc)
    return acc


def find_ungrounded(answer: str, evidence: list[Any]) -> list[str]:
    """Numbers in ``answer`` that do not occur in any evidence (tool results, user text)."""
    allowed: set[float] = set(FREE_NUMBERS)
    for e in evidence:
        _numbers_in_obj(e, allowed)
    bad = []
    for m in _NUM.findall(answer or ""):
        try:
            v = float(m.replace(",", ""))
        except ValueError:
            continue
        if v not in allowed and abs(v) not in allowed and m not in bad:
            bad.append(m)
    return bad


def _collect_sources(obj: Any, acc: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if isinstance(obj, dict):
        src = obj.get("source")
        if isinstance(src, dict) and src.get("source_file") and src not in acc:
            acc.append({k: src[k] for k in ("source_file", "page", "table_row", "region") if k in src})
        for v in obj.values():
            _collect_sources(v, acc)
    elif isinstance(obj, list):
        for v in obj:
            _collect_sources(v, acc)
    return acc


# ------------------------------------------------------------------ assistant

class CatalogAssistant:
    def __init__(self, client: ChatClient, engine: CatalogQueryEngine, model: str,
                 *, max_tool_rounds: int = MAX_TOOL_ROUNDS, temperature: float = 0.0,
                 max_revisions: int = 1, checker: GroundingChecker | None = None):
        self.client, self.engine, self.model = client, engine, model
        self.max_tool_rounds, self.temperature = max_tool_rounds, temperature
        self.max_revisions = max_revisions
        self.checker = checker or GroundingChecker(engine)

    def _complete(self, messages: list[dict[str, Any]], tool_choice: str = "auto"):
        try:
            return self.client.chat.completions.create(
                model=self.model, messages=messages, tools=TOOLS, tool_choice=tool_choice,
                temperature=self.temperature,
            )
        except Exception as exc:  # openai.APIError and friends
            raise AssistantError(f"LLM request failed: {type(exc).__name__}") from exc

    def chat(self, message: str, history: list[dict[str, str]] | None = None) -> AssistantReply:
        messages: list[dict[str, Any]] = [{"role": "system", "content": SYSTEM_PROMPT}]
        for turn in history or []:
            if turn.get("role") in ("user", "assistant") and turn.get("content"):
                messages.append({"role": turn["role"], "content": turn["content"]})
        messages.append({"role": "user", "content": message})

        records: list[ToolCallRecord] = []
        for _ in range(self.max_tool_rounds + 1):
            response = self._complete(messages)
            msg = response.choices[0].message
            calls = list(getattr(msg, "tool_calls", None) or [])
            if not calls:
                return self._finish(msg.content or "", records, message, history, messages)
            messages.append({
                "role": "assistant", "content": msg.content or "",
                "tool_calls": [{"id": c.id, "type": "function",
                                "function": {"name": c.function.name,
                                             "arguments": c.function.arguments}} for c in calls],
            })
            for c in calls:
                result = execute_tool(self.engine, c.function.name, c.function.arguments)
                records.append(ToolCallRecord(c.function.name, c.function.arguments or "", result,
                                              result.get("error") if isinstance(result, dict) else None))
                log.info("tool %s -> %s", c.function.name, "error" if "error" in result else "ok")
                messages.append({"role": "tool", "tool_call_id": c.id,
                                 "content": json.dumps(result, ensure_ascii=False, default=str)})
        raise AssistantError(f"no final answer after {self.max_tool_rounds} tool rounds")

    def _check(self, answer: str, records: list[ToolCallRecord], evidence: list[Any], user_text: str):
        ungrounded = find_ungrounded(answer, evidence)
        parsed = []
        for r in records:
            try:
                args = json.loads(r.arguments) if r.arguments.strip() else {}
            except (json.JSONDecodeError, AttributeError):
                args = {}
            parsed.append((r.name, args if isinstance(args, dict) else {}, r.result))
        return ungrounded, self.checker.check(answer, parsed, user_text)

    def _finish(self, answer: str, records: list[ToolCallRecord], message: str,
                history: list[dict[str, str]] | None, messages: list[dict[str, Any]]) -> AssistantReply:
        user_text = " ".join([message] + [t.get("content", "") for t in history or []
                                          if t.get("role") == "user"])
        evidence: list[Any] = [user_text] + [r.result for r in records]
        ungrounded, report = self._check(answer, records, evidence, user_text)
        draft, revised = None, False
        for _ in range(self.max_revisions):
            if not ungrounded and report.ok:
                break
            # One deterministic revision round: tools disabled, the model may only rewrite.
            note = revision_request(report)
            if ungrounded:
                note += "\nThese numbers do not appear in any tool result: " + ", ".join(ungrounded)
            messages = messages + [{"role": "assistant", "content": answer},
                                   {"role": "user", "content": note}]
            response = self._complete(messages, tool_choice="none")
            draft, revised = draft or answer, True
            answer = response.choices[0].message.content or answer
            ungrounded, report = self._check(answer, records, evidence, user_text)
            log.info("revised answer: ungrounded=%d unsupported=%d omitted=%d",
                     len(ungrounded), len(report.unsupported), len(report.omitted))
        sources: list[dict[str, Any]] = []
        for r in records:
            _collect_sources(r.result, sources)
        if not report.ok:
            answer = answer.rstrip() + footnote(report)   # never let a known problem pass silently
        grounded = not ungrounded and not report.unsupported
        if not grounded:
            log.warning("answer not grounded: %d ungrounded number(s), %d unsupported claim(s)",
                        len(ungrounded), len(report.unsupported))
        return AssistantReply(
            answer=answer, tool_calls=records, sources=sources, grounded=grounded,
            ungrounded_values=ungrounded,
            unsupported_claims=[{"product_id": u.product_id, "claim": u.claim, "kind": u.kind}
                                for u in report.unsupported],
            omitted_values=[{"product_id": o.product_id, "attribute": o.attribute, "mode": o.mode,
                             "value": o.expect} for o in report.omitted],
            revised=revised, draft_answer=draft,
        )
