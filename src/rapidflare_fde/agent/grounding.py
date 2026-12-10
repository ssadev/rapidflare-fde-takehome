"""Product-aware grounding and completeness checks for assistant answers (deterministic).

The numeric check in ``assistant.find_ungrounded`` only asks whether a number occurs
*somewhere* in the tool results. This module checks claims **per product**:

1. **Scoping.** The answer is split into product scopes using headings, bold list items,
   tables (product columns or product rows) and explicit product-name mentions. Lines that
   say a value is "not stated" (and blocks introduced by such a line) are not checked.
2. **Support.** Inside a product's scope:
   * every number must occur in *that product's* tool evidence;
   * every catalog term (CPU core names, GPU architectures, memory types, PoE standards,
     cellular, IP ratings, JetPack versions, certifications, ...) must occur in that
     product's evidence (word-boundary match, so LPDDR5 never matches LPDDR5X);
   * every feature keyword (HDMI, Wi-Fi, PoE, CAN, 5G, ...) must be backed by a stated
     attribute or text for that product;
   * every cited PDF must be that product's datasheet.
3. **Completeness.** Values returned for explicitly requested attributes (compare_products,
   get_product with attributes), including Super-mode counterparts and TOPS
   precision/sparsity, must appear in that product's scope.

Evidence is attached to a product only through the tool result structure (product ids), so
a module's datasheet values never count as evidence for its developer kit.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from rapidflare_fde.catalog.query_engine import CatalogQueryEngine

_NUM = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")
FREE_NUMBERS = {float(n) for n in range(0, 11)}
NEGATION = re.compile(
    r"not (?:stated|available|specified|listed|provided|included|evaluated|mentioned)|unspecified|"
    r"no data|unknown|missing|absent|"
    r"does not (?:state|contain|list|include)|isn't stated|n/a\b|could not be (?:evaluated|checked)",
    re.IGNORECASE,
)
_PDF = re.compile(r"[\w.\-]+\.pdf", re.IGNORECASE)
_PAGE_REF = re.compile(r"(?:\bp\.|\bpage|\brow)\s*\d+", re.IGNORECASE)
_LIST_MARKER = re.compile(r"^\s*(?:[-*]\s*)?\d+[.)]\s", re.MULTILINE)

# Feature keyword -> attribute keys that support it (any stated, truthy one suffices).
FEATURES: dict[str, tuple[str, ...]] = {
    r"\bHDMI\b": ("has_hdmi",),
    r"\bDisplay\s?Port\b": ("has_displayport",),
    r"\bWi-?Fi\b": ("has_wifi_bt",),
    r"\bBluetooth\b": ("has_wifi_bt",),
    r"\bPoE\b": ("has_poe", "poe_ports", "poe_standard", "poe_power_budget"),
    r"\bCAN\b": ("has_can", "can_ports"),
    r"\bLTE\b|\b4G\b|\b5G\b|\bcellular\b": ("cellular",),
    r"\bSIM\b": ("has_sim",),
    r"\bM\.2\b": ("has_m2", "m2_slots", "m2_slot_specs"),
    r"\bm?PCIe\b|\bMini-PCIe\b": ("has_mpcie", "mpcie_slots", "pcie_max_gen"),
    r"\bGMSL\b": ("camera_inputs_gmsl",),
    r"\bMIPI\b|\bCSI\b": ("camera_inputs_mipi",),
    r"\bSD(?:/TF)? card\b": ("has_sd_card",),
    r"\bserial\b|\bRS-?232\b|\bRS-?485\b": ("has_serial", "serial_ports"),
    r"\bUSB\b": ("usb_ports",),
    r"\bEthernet\b|\bGbE\b": ("ethernet_ports", "max_ethernet_gbps"),
}


@dataclass
class ProductEvidence:
    product_id: str
    blob: str = ""                                  # all returned text for this product
    numbers: set[float] = field(default_factory=set)
    attributes: set[str] = field(default_factory=set)   # attributes with a stated value
    source_files: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class UnsupportedClaim:
    product_id: str
    claim: str
    kind: str          # number | term | feature | citation
    line: str


@dataclass(frozen=True)
class ExpectedValue:
    product_id: str
    attribute: str
    display_name: str
    mode: str | None
    expect: str        # text that must appear (number as text, term, precision...)
    numeric: float | None
    cite: str | None
    unit: str | None = None


@dataclass
class GroundingReport:
    unsupported: list[UnsupportedClaim] = field(default_factory=list)
    omitted: list[ExpectedValue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.unsupported and not self.omitted


# ======================================================================= evidence

def _numbers(text: str) -> set[float]:
    out = set()
    for m in _NUM.findall(text or ""):
        try:
            v = float(m.replace(",", ""))
        except ValueError:
            continue
        out |= {v, abs(v)}
    return out


def _value_stated(v: dict[str, Any]) -> bool:
    return v.get("value") not in (None, False, "", [])


class EvidenceIndex:
    """Per-product evidence built from tool results (keyed by product_id only)."""

    def __init__(self) -> None:
        self.products: dict[str, ProductEvidence] = {}
        self.expected: list[ExpectedValue] = []

    def _ev(self, pid: str) -> ProductEvidence:
        return self.products.setdefault(pid, ProductEvidence(pid))

    def _add(self, pid: str, obj: Any) -> None:
        ev = self._ev(pid)
        text = json.dumps(obj, ensure_ascii=False, default=str)
        ev.blob += "\n" + text
        ev.numbers |= _numbers(text)
        for src in _iter_sources(obj):
            ev.source_files.add(src)

    def _add_value(self, pid: str, v: dict[str, Any], *, expect: bool) -> None:
        self._add(pid, v)
        if _value_stated(v):
            self._ev(pid).attributes.add(v.get("attribute", ""))
            for key in _keys_for_attribute(v.get("attribute", "")):
                self._ev(pid).attributes.add(key)
        if expect and _value_stated(v):
            self.expected += _expectations(pid, v)

    def add_result(self, tool: str, result: dict[str, Any], args: dict[str, Any] | None = None) -> None:
        if not isinstance(result, dict) or "error" in result:
            return
        if tool == "find_products":
            self._add_resolution(result)
        elif tool == "get_product":
            res = result.get("resolution", {})
            self._add_resolution(res)
            prod = (res.get("product") or {}).get("product_id")
            if prod:
                self._add(prod, result.get("product", {}))
                explicit = bool((args or {}).get("attributes"))     # requested, not a full dump
                for v in result.get("specifications", []):
                    self._add_value(prod, v, expect=explicit)
        elif tool == "filter_products":
            for m in result.get("matches", []):
                pid = m["product"]["product_id"]
                self._add(pid, m["product"])
                for v in m.get("values", []):
                    self._add_value(pid, v, expect=False)
        elif tool == "compare_products":
            for p in result.get("products", []):
                self._add(p["product_id"], p)
            for row in result.get("rows", []):
                for pid, v in (row.get("values") or {}).items():
                    if v:
                        self._add_value(pid, v, expect=True)
            for r in result.get("unresolved", []):
                self._add_resolution(r)

    def _add_resolution(self, res: dict[str, Any]) -> None:
        for p in ([res.get("product")] if res.get("product") else []) + res.get("candidates", []):
            self._add(p["product_id"], p)
        for pid, values in (res.get("candidate_key_specs") or {}).items():
            for v in values:
                self._add_value(pid, v, expect=False)
        for rel in res.get("related", []):
            self._add(rel["product"]["product_id"], rel)


def _iter_sources(obj: Any) -> Iterable[str]:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "source_file" and isinstance(v, str):
                yield v
            else:
                yield from _iter_sources(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _iter_sources(v)


_ATTR_KEYS = {
    "memory_gb": "memory_capacity", "poe_ports": "poe_ports", "ethernet_ports": "ethernet_ports",
    "usb_ports": "usb_ports", "can_ports": "can_ports", "serial_ports": "serial_ports",
    "camera_inputs_mipi": "camera_inputs_mipi", "camera_inputs_gmsl": "camera_inputs_gmsl",
    "m2_slots": "m2_slots", "cellular": "cellular", "poe_standard": "poe_standard",
    "max_ethernet_gbps": "max_ethernet_gbps",
}


def _keys_for_attribute(attr: str) -> set[str]:
    return {attr, _ATTR_KEYS.get(attr, attr)}


def _fmt(v: float) -> str:
    return f"{v:g}"


def _expectations(pid: str, v: dict[str, Any]) -> list[ExpectedValue]:
    attr, disp, mode = v.get("attribute", ""), v.get("display_name", ""), v.get("mode")
    src = v.get("source") or {}
    cite = f"{src.get('source_file')} p.{src.get('page')}" if src.get("source_file") else None
    val = v.get("value")
    out: list[ExpectedValue] = []
    if isinstance(val, bool):
        return out
    unit = v.get("unit")
    if isinstance(val, int | float):
        out.append(ExpectedValue(pid, attr, disp, mode, _fmt(val), float(val), cite, unit))
    elif isinstance(val, dict):          # range
        for k in ("min", "max"):
            if isinstance(val.get(k), int | float):
                out.append(ExpectedValue(pid, attr, disp, mode, _fmt(val[k]), float(val[k]), cite, unit))
    elif isinstance(val, str) and len(val) <= 40:
        out.append(ExpectedValue(pid, attr, disp, mode, val, None, cite))
    q = v.get("qualifiers") or {}
    for k in ("precision", "sparsity"):
        if q.get(k):
            out.append(ExpectedValue(pid, attr, disp, mode, q[k], None, cite))
    return out


# ======================================================================= vocabulary

def catalog_terms(engine: CatalogQueryEngine) -> set[str]:
    """Product-distinguishing technical terms taken from the catalog itself."""
    terms: set[str] = set()
    for s in engine.catalog.specs:
        k = s.attribute_key
        if k == "cpu_type" and s.value_text:
            terms |= set(re.findall(r"(?:\d+-core\s+|dual-)([A-Za-z][\w-]+)", s.value_text))
        elif k in {"gpu_architecture", "memory_type", "poe_standard", "cellular", "ip_rating",
                   "sdk_support", "cooling"} and s.value_text:
            terms.add(s.value_text)
        elif k in {"certifications", "mounting"} and s.value_list:
            terms |= {t for t in s.value_list if len(t) >= 3}
        elif k == "form_factor" and s.qualifiers.get("connector"):
            terms.add(s.qualifiers["connector"])
        elif k == "lifecycle_status" and s.value_text == "EOL":
            terms.add("EOL")
    return {t for t in terms if t and t not in {"Fan/Fanless", "Desktop"}}


def _term_re(term: str, *, ignore_case: bool | None = None) -> re.Pattern[str]:
    """Word-bounded term pattern. Technical tokens (with a digit) match case-insensitively
    (LPDDR4x == LPDDR4X); plain words are case-sensitive so 'reach' != 'REACH'."""
    if ignore_case is None:
        ignore_case = any(ch.isdigit() for ch in term)
    return re.compile(rf"(?<![\w-]){re.escape(term)}(?![\w])", re.IGNORECASE if ignore_case else 0)


# ======================================================================= scoping

class ProductNames:
    """Detects product mentions (display name, product name, id, short name) in answer text."""

    def __init__(self, engine: CatalogQueryEngine):
        aliases: dict[str, set[str]] = {}
        for pid, r in engine.rows.items():
            names = {pid, r["display_name"], r["product_name"]}
            parts = (r["product_name"] or "").split()
            if len(parts) >= 3 and parts[0] in {"Jetson", "IGX"}:
                names.add(" ".join(parts[1:]))          # e.g. "AGX Orin 64GB"
            for n in names:
                key = " ".join(re.split(r"[\s_\-]+", n.casefold())).strip()
                if key:
                    aliases.setdefault(key, set()).add(pid)
        unique = [(a, next(iter(p))) for a, p in aliases.items() if len(p) == 1]
        unique.sort(key=lambda x: -len(x[0]))           # longest first
        self.patterns = [
            (re.compile(r"(?<![\w])" + r"[\s_\-]+".join(map(re.escape, a.split())) + r"(?![\w])",
                        re.IGNORECASE), pid)
            for a, pid in unique]

    def find(self, text: str) -> tuple[set[str], str]:
        """Products mentioned in ``text`` and the original text with those names blanked out."""
        found: set[str] = set()
        for rx, pid in self.patterns:
            if rx.search(text):
                found.add(pid)
                text = rx.sub(" ", text)
        return found, text


@dataclass
class Segment:
    text: str
    scope: frozenset[str]


def _is_heading(line: str) -> bool:
    s = line.strip()
    return s.startswith("#") or bool(re.match(r"^(?:[-*]|\d+\.)?\s*\*\*[^*]+\*\*\s*:?\s*$", s))


def segment_answer(answer: str, names: ProductNames) -> list[Segment]:
    segs: list[Segment] = []
    current: frozenset[str] = frozenset()
    negated_block = False
    table_cols: list[frozenset[str]] | None = None
    table_products: frozenset[str] = frozenset()
    for raw in answer.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                continue
            if table_cols is None:
                table_cols = [frozenset(names.find(c)[0]) for c in cells]
                table_products = frozenset().union(*table_cols)
                negated_block = False
                continue
            if any(table_cols):
                for i, cell in enumerate(cells):
                    scope = table_cols[i] if i < len(table_cols) else frozenset()
                    if scope and not NEGATION.search(cell):
                        segs.append(Segment(names.find(cell)[1], scope))
            else:
                found, cleaned = names.find(line)
                if found and not NEGATION.search(line):
                    segs.append(Segment(cleaned, frozenset(found)))
                table_products |= frozenset(found)
            continue
        if table_cols is not None:
            current, table_cols = table_products, None
        found, cleaned = names.find(line)
        if _is_heading(line):
            negated_block = bool(NEGATION.search(line))
            if found:
                current = frozenset(found)
            continue
        if NEGATION.search(line):
            if line.endswith(":") or not found:
                negated_block = negated_block or line.endswith(":")
            continue
        if negated_block:
            continue
        scope = frozenset(found) if found else current
        if scope:
            segs.append(Segment(cleaned, scope))
    return segs


# ======================================================================= checks

class GroundingChecker:
    def __init__(self, engine: CatalogQueryEngine):
        self.engine = engine
        self.names = ProductNames(engine)
        self.terms = sorted(catalog_terms(engine), key=len, reverse=True)
        self._term_res = [(t, _term_re(t)) for t in self.terms]
        # case-insensitive except CAN (avoid the English word "can")
        self._feature_res = [(re.compile(p, 0 if "CAN" in p else re.IGNORECASE), keys)
                             for p, keys in FEATURES.items()]
        self._name_numbers = {pid: _numbers(f"{r['display_name']} {pid}") for pid, r in engine.rows.items()}

    def check(self, answer: str, tool_results: list[tuple[str, dict[str, Any], dict[str, Any]]],
              user_text: str = "") -> GroundingReport:
        """tool_results: (tool name, parsed arguments, result) for every call in the turn."""
        idx = EvidenceIndex()
        for tool, args, result in tool_results:
            idx.add_result(tool, result, args)
        report = GroundingReport()
        # In product scope small numbers are real specs (ports, cores), so no 0-10 exemption;
        # only list markers ("1.", "2)") are stripped. Numbers from the user's question are allowed.
        allowed_free = _numbers(user_text)
        seen_text: dict[str, list[str]] = {}

        for seg in segment_answer(answer, self.names):
            evs = [idx.products.get(pid) for pid in seg.scope]
            evs = [e for e in evs if e is not None]
            if not evs:
                continue          # products not returned by any tool: global check covers numbers
            for pid in seg.scope:
                seen_text.setdefault(pid, []).append(seg.text)
            blob = "\n".join(e.blob for e in evs)
            attrs = set().union(*(e.attributes for e in evs))
            files = set().union(*(e.source_files for e in evs))
            nums = set().union(*(e.numbers for e in evs)) | allowed_free
            for pid in seg.scope:
                nums |= self._name_numbers.get(pid, set())
            owner = ",".join(sorted(seg.scope))
            text = seg.text
            # citations must belong to the scoped product(s)
            for f in _PDF.findall(text):
                if f not in files:
                    report.unsupported.append(UnsupportedClaim(owner, f, "citation", text.strip()))
            body = _LIST_MARKER.sub(" ", _PAGE_REF.sub(" ", _PDF.sub(" ", text)))
            for m in _NUM.findall(body):
                v = float(m.replace(",", ""))
                if v not in nums and abs(v) not in nums:
                    report.unsupported.append(UnsupportedClaim(owner, m, "number", text.strip()))
            for term, rx in self._term_res:
                if rx.search(body) and not rx.search(blob):
                    report.unsupported.append(UnsupportedClaim(owner, term, "term", text.strip()))
                    body = rx.sub(" ", body)
            for rx, keys in self._feature_res:
                m = rx.search(body)
                if m and not (attrs & set(keys)) and not rx.search(blob):
                    report.unsupported.append(UnsupportedClaim(owner, m.group(0), "feature", text.strip()))

        # completeness: requested values must appear in their product's scope
        for e in idx.expected:
            text = "\n".join(seen_text.get(e.product_id, []))
            if e.numeric is not None:
                present = e.numeric in _numbers(_PAGE_REF.sub(" ", _PDF.sub(" ", text)))
            else:
                present = bool(_term_re(e.expect, ignore_case=True).search(text))
            if not present and e not in report.omitted:
                report.omitted.append(e)
        report.unsupported = list(dict.fromkeys(report.unsupported))
        return report


def revision_request(report: GroundingReport) -> str:
    lines = ["AUTOMATED REVIEW: your draft answer failed the catalog grounding check. Rewrite the "
             "complete answer using ONLY the tool results above. Do not add any new facts."]
    if report.unsupported:
        lines.append("These statements are NOT supported by the tool results for the product they "
                     "are attributed to. Remove each one, or say the datasheet does not state it. "
                     "Never move a value from one product to another (e.g. module vs developer kit):")
        lines += [f"- [{u.product_id}] {u.kind} '{u.claim}' in: {u.line[:160]}" for u in report.unsupported]
    if report.omitted:
        lines.append("These values were returned for the attributes requested but are missing from "
                     "your answer. Include each one under its product, labelled with its mode (base or "
                     "Super mode) and TOPS precision/sparsity where given:")
        lines += [f"- [{o.product_id}] ({o.mode or 'base'}) " + _describe(o).split(" ", 1)[1]
                  for o in report.omitted]
    return "\n".join(lines)


def _describe(o: ExpectedValue) -> str:
    label = o.display_name
    if o.mode == "super" and "super" not in label.casefold():
        label += " (Super mode)"
    value = f"{o.expect} {o.unit}" if o.numeric is not None and o.unit else o.expect
    return f"{o.product_id} {label}: {value}" + (f" [{o.cite}]" if o.cite else "")


def footnote(report: GroundingReport) -> str:
    """Deterministic note appended when problems remain after revision."""
    parts = []
    if report.unsupported:
        parts.append("⚠️ Automated check: these statements could not be verified in the catalog for the "
                     "product they refer to: " + "; ".join(
                         f"{u.claim} ({u.product_id})" for u in report.unsupported) + ".")
    if report.omitted:
        parts.append("Also returned by the catalog: " + "; ".join(_describe(o) for o in report.omitted) + ".")
    return "\n\n---\n" + "\n".join(parts) if parts else ""
