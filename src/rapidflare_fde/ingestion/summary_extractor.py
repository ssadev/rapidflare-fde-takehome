"""Summary paragraph rules S01–S11 (docs/normalization_rules.md section 5).

Two kinds of output:

* **Facts** (S01, S02, S04, S07, S09): values that exist only in the summary. They
  become ``ProductSpecification`` rows with ``source_region=summary``.
* **Claims** (S03, S05, S06, S08, S10, S11): summary numbers that restate a table
  spec. ``resolve_claims`` checks each claim against the table specs:
  - match in some mode   -> no new row; the matched mode is recorded
                            (S03 also adds precision/sparsity qualifiers to the TOPS row);
  - mismatch             -> SUMMARY_TABLE_CONFLICT; the summary value is kept as its own
                            summary row, and the table value is never touched;
  - no table spec at all -> SUMMARY_ONLY_FACT; a summary row is written.

``value_raw`` of a summary row is the exact matched text, so it can be found in the summary.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from enum import StrEnum

from rapidflare_fde.catalog.schema import (
    Mode,
    ProductSpecification,
    Provenance,
    Severity,
    SourceRegion,
    ValueType,
)
from rapidflare_fde.ingestion.attribute_registry import REGISTRY
from rapidflare_fde.ingestion.issues import IssueDraft
from rapidflare_fde.ingestion.normalizer import to_number

SUMMARY_TABLE_CONFLICT = "SUMMARY_TABLE_CONFLICT"
SUMMARY_ONLY_FACT = "SUMMARY_ONLY_FACT"
PRICE_FROM_SUMMARY = "PRICE_FROM_SUMMARY"
BASIS_CONFLICT = "BASIS_CONFLICT"

_N = r"\d[\d,]*(?:\.\d+)?"

RULES: dict[str, re.Pattern[str]] = {
    "S01": re.compile(r"(\d+)-year lifecycle \(until (\d{4})\)", re.IGNORECASE),
    "S02": re.compile(r"P/N ([\d-]{10,})"),
    "S03": re.compile(rf"({_N})\s+(INT8|FP4|FP8|FP16)\s+(TOPS|TFLOPS)(?:\s*\(([^)]*)\))?"),
    "S04": re.compile(r"(\d+(?:\.\d+)?)\s+(GFLOPS|TFLOPS)\s+FP16"),
    "S05": re.compile(r"(\d+(?:\.\d+)?)\s*[–-]\s*(\d+(?:\.\d+)?)\s*W\b"),
    "S06a": re.compile(r"(\d+)\s*GB\s+LPDDR\w+"),
    "S06b": re.compile(r"\((\d+(?:\.\d+)?) GB/s\)"),
    # \b after the core name stops backtracking from defeating the GPU lookahead
    # ("2560-core Blackwel" would otherwise slip through).
    "S07": re.compile(r"\b((?:dual-\w+\s*\+\s*)?\d+-core\s+[\w-]+)\b(?!\s+GPU)"),
    "S08": re.compile(r"(\d+)\s+CUDA\s*\+\s*(\d+)\s+Tensor"),
    "S09": re.compile(r"\$(\d[\d,]*(?:\.\d{2})?)"),
    "S10": re.compile(r"(-?\d+)\s*(?:to|~)\s*\+?(-?\d+)\s*°?\s?C\b"),
    "S11": re.compile(r"(\d+)\s*[–-]\s*(\d+)\s*V(?:DC)?\b"),
}

# S03 (precision, unit) -> attribute key the claim restates
S03_TARGETS = {("INT8", "TOPS"): "ai_perf_tops", ("FP4", "TFLOPS"): "fp4_tflops",
               ("FP16", "TFLOPS"): "fp16_tflops"}


class ClaimStatus(StrEnum):
    MATCHED = "matched"
    CONFLICT = "conflict"
    SUMMARY_ONLY = "summary_only"


@dataclass(frozen=True)
class Target:
    key: str
    field: str            # "num" | "min" | "max" | "range"
    value: float | tuple[float, float]


@dataclass
class Claim:
    rule: str
    text: str                                  # exact matched summary text
    targets: list[Target]
    mode_hint: Mode | None = None              # e.g. "(Super mode)" restricts matching
    qualifiers: dict[str, str] = field(default_factory=dict)   # S03 precision/sparsity
    status: ClaimStatus | None = None
    matched_mode: Mode | None = None


@dataclass
class SummaryExtraction:
    facts: list[ProductSpecification] = field(default_factory=list)
    claims: list[Claim] = field(default_factory=list)
    issues: list[IssueDraft] = field(default_factory=list)


# ------------------------------------------------------------------ helpers

def _num(s: str) -> int | float:
    return to_number(s)


def _prov(source_file: str, page: int, rule: str) -> Provenance:
    return Provenance(source_file=source_file, page=page, region=SourceRegion.SUMMARY,
                      method=f"regex:{rule}")


def _summary_spec(
    product_id: str, key: str, text: str, prov: Provenance, *, mode: Mode = Mode.BASE,
    num: int | float | None = None, lo: float | None = None, hi: float | None = None,
    items: list[str] | None = None, text_value: str | None = None, unit: str | None = None,
    qualifiers: dict[str, str] | None = None, warnings: list[str] | None = None,
    vtype: ValueType | None = None,
) -> ProductSpecification:
    d = REGISTRY[key]
    return ProductSpecification(
        product_id=product_id, attribute_key=key, mode=mode, spec_group=d.spec_group,
        attribute_raw=f"{d.display_name} (summary {prov.method.removeprefix('regex:')})",
        value_raw=text, value_type=vtype or d.value_type, value_num=num, value_min=lo,
        value_max=hi, value_list=items, value_text=text_value, unit=unit if unit is not None else d.canonical_unit,
        qualifiers=qualifiers or {}, provenance=prov, warnings=warnings or [],
    )


# ------------------------------------------------------------------- extract

def extract_summary(
    summary: str | None, *, product_id: str, source_file: str, page: int | None
) -> SummaryExtraction:
    """Apply S01–S11 to one summary paragraph."""
    out = SummaryExtraction()
    if not summary or not page:
        return out
    P = lambda rule: _prov(source_file, page, rule)  # noqa: E731

    # ---- facts
    for m in RULES["S01"].finditer(summary):
        out.facts.append(_summary_spec(product_id, "lifecycle_until", m.group(0), P("S01"),
                                       num=int(m.group(2)), unit="year",
                                       qualifiers={"commitment_years": m.group(1)}))
        break
    pns = [m.group(1) for m in RULES["S02"].finditer(summary)]
    if pns:
        text = "; ".join(m.group(0) for m in RULES["S02"].finditer(summary))
        out.facts.append(_summary_spec(
            product_id, "part_numbers_mentioned", text, P("S02"), items=pns,
            qualifiers={"note": "part numbers mentioned in summary; may include related SKUs"}))
    if m := RULES["S04"].search(summary):
        value, unit = _num(m.group(1)), m.group(2)
        factor = REGISTRY["fp16_tflops"].unit_aliases[unit]
        q = {"precision": "FP16"} | ({"converted_from": unit} if unit != "TFLOPS" else {})
        out.facts.append(_summary_spec(product_id, "fp16_tflops", m.group(0), P("S04"),
                                       num=round(value * factor, 9), unit="TFLOPS", qualifiers=q))
    cpu = [m.group(1) for m in RULES["S07"].finditer(summary)]
    if cpu:
        out.facts.append(_summary_spec(product_id, "cpu_type", cpu[0], P("S07"),
                                       text_value=cpu[0]))
    if m := RULES["S09"].search(summary):
        out.facts.append(_summary_spec(product_id, "list_price_usd", m.group(0), P("S09"),
                                       num=_num(m.group(1)), unit="USD"))
        out.issues.append(IssueDraft(PRICE_FROM_SUMMARY,
                                     f"list price {m.group(0)} taken from summary; may be outdated",
                                     severity=Severity.INFO, attribute_key="list_price_usd",
                                     page=page))

    # ---- claims
    for m in RULES["S03"].finditer(summary):
        precision, unit, paren = m.group(2).upper(), m.group(3), (m.group(4) or "")
        key = S03_TARGETS.get((precision, unit))
        if key is None:
            continue
        tokens = {t.strip().casefold() for t in paren.split(",")}
        q = {"precision": precision}
        if "sparse" in tokens:
            q["sparsity"] = "sparse"
        elif "dense" in tokens:
            q["sparsity"] = "dense"
        hint = Mode.SUPER if "super mode" in tokens else None
        out.claims.append(Claim("S03", m.group(0), [Target(key, "num", _num(m.group(1)))],
                                mode_hint=hint, qualifiers=q))
    for m in RULES["S05"].finditer(summary):
        out.claims.append(Claim("S05", m.group(0), [Target(
            "power_envelope", "range", (_num(m.group(1)), _num(m.group(2))))]))
    for m in RULES["S06a"].finditer(summary):
        out.claims.append(Claim("S06", m.group(0),
                                [Target("memory_capacity", "num", _num(m.group(1)))]))
    for m in RULES["S06b"].finditer(summary):
        out.claims.append(Claim("S06", m.group(0),
                                [Target("memory_bandwidth", "num", _num(m.group(1)))]))
    for m in RULES["S08"].finditer(summary):
        out.claims.append(Claim("S08", m.group(0), [Target("gpu_cuda_cores", "num", _num(m.group(1)))]))
        out.claims.append(Claim("S08", m.group(0), [Target("gpu_tensor_cores", "num", _num(m.group(2)))]))
    for m in RULES["S10"].finditer(summary):
        out.claims.append(Claim("S10", m.group(0), [
            Target("device_op_temp_min", "num", _num(m.group(1))),
            Target("device_op_temp_max", "num", _num(m.group(2)))]))
    for m in RULES["S11"].finditer(summary):
        out.claims.append(Claim("S11", m.group(0), [Target(
            "power_input_voltage", "range", (_num(m.group(1)), _num(m.group(2))))]))
    return out


# ------------------------------------------------------------------- resolve

def _eq(a: float | None, b: float | None) -> bool:
    return a is not None and b is not None and math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)


def _target_matches(t: Target, spec: ProductSpecification) -> bool:
    if t.field == "range":
        lo, hi = t.value  # type: ignore[misc]
        return _eq(spec.value_min, lo) and _eq(spec.value_max, hi)
    return _eq(spec.value_num, t.value)  # type: ignore[arg-type]


def _fmt(t: Target) -> str:
    if t.field == "range":
        lo, hi = t.value  # type: ignore[misc]
        return f"{lo}–{hi}"
    return str(t.value)


def _table_value(spec: ProductSpecification) -> str:
    return spec.value_raw


def resolve_claims(
    claims: list[Claim], table_specs: list[ProductSpecification], *,
    product_id: str, source_file: str, page: int,
) -> tuple[list[ProductSpecification], list[IssueDraft]]:
    """Check claims against table specs. Table values are never modified.

    Returns summary rows to add (conflicts and summary-only facts) and issues.
    Matching S03 claims add precision/sparsity qualifiers to the matched table
    row (qualifiers only; ``basis_source=summary``) unless the table basis already
    states them. A disagreement there is reported as BASIS_CONFLICT.
    """
    index: dict[tuple[str, Mode], ProductSpecification] = {}
    for s in table_specs:
        if s.provenance.region is SourceRegion.TABLE and not s.parse_failed:
            index.setdefault((s.attribute_key, s.mode), s)

    rows: list[ProductSpecification] = []
    issues: list[IssueDraft] = []
    written: set[tuple[str, Mode]] = set()

    for c in claims:
        modes = [c.mode_hint] if c.mode_hint else [Mode.BASE, Mode.SUPER]
        keys = {t.key for t in c.targets}
        present = [(k, m) for k in keys for m in Mode if (k, m) in index]
        if not present:
            c.status = ClaimStatus.SUMMARY_ONLY
            mode = c.mode_hint or Mode.BASE
            issues.append(IssueDraft(
                SUMMARY_ONLY_FACT, f"summary states {c.text!r}; no table value for {sorted(keys)}",
                severity=Severity.INFO, attribute_key=c.targets[0].key, page=page,
                details={"rule": c.rule, "summary_text": c.text}))
            for t in c.targets:
                if (t.key, mode) not in written:
                    rows.append(_claim_row(c, t, mode, product_id, source_file, page, []))
                    written.add((t.key, mode))
            continue

        for m in modes:
            if all((t.key, m) in index and _target_matches(t, index[(t.key, m)])
                   for t in c.targets):
                c.status, c.matched_mode = ClaimStatus.MATCHED, m
                break
        if c.status is ClaimStatus.MATCHED:
            if c.rule == "S03":
                issues += _apply_basis(c, index[(c.targets[0].key, c.matched_mode)], page)
            continue

        c.status = ClaimStatus.CONFLICT
        mode = c.mode_hint or Mode.BASE
        table_vals = {f"table[{k}:{m.value}]": _table_value(index[(k, m)]) for k, m in present}
        issues.append(IssueDraft(
            SUMMARY_TABLE_CONFLICT,
            f"summary {c.text!r} does not match the table "
            f"({'; '.join(f'{k}={v}' for k, v in table_vals.items())}); table value kept",
            severity=Severity.WARNING, attribute_key=c.targets[0].key, page=page,
            details={"rule": c.rule, "summary_text": c.text,
                     "summary_value": ", ".join(_fmt(t) for t in c.targets)} | table_vals))
        for t in c.targets:
            if (t.key, mode) not in written:
                rows.append(_claim_row(c, t, mode, product_id, source_file, page,
                                       [SUMMARY_TABLE_CONFLICT]))
                written.add((t.key, mode))
    return rows, issues


def _apply_basis(c: Claim, spec: ProductSpecification, page: int) -> list[IssueDraft]:
    q = dict(spec.qualifiers)
    issues: list[IssueDraft] = []
    added = False
    for k, v in c.qualifiers.items():
        if k not in q:
            q[k] = v
            added = True
        elif q[k] != v:
            issues.append(IssueDraft(
                BASIS_CONFLICT, f"summary says {k}={v!r}, table basis says {q[k]!r}; table kept",
                severity=Severity.WARNING, attribute_key=spec.attribute_key, page=page,
                details={"summary_text": c.text, k: q[k]}))
    if added:
        q.setdefault("basis_source", "summary")
        spec.qualifiers = q
    return issues


def _claim_row(
    c: Claim, t: Target, mode: Mode, product_id: str, source_file: str, page: int,
    warnings: list[str],
) -> ProductSpecification:
    prov = _prov(source_file, page, c.rule)
    q = dict(c.qualifiers) | {"claim_of": t.key}
    if t.field == "range":
        lo, hi = t.value  # type: ignore[misc]
        return _summary_spec(product_id, t.key, c.text, prov, mode=mode, lo=lo, hi=hi,
                             qualifiers=q, warnings=warnings, vtype=ValueType.RANGE)
    num = t.value
    vtype = REGISTRY[t.key].value_type
    if vtype is ValueType.INTEGER and isinstance(num, float):
        vtype = ValueType.NUMBER
    return _summary_spec(product_id, t.key, c.text, prov, mode=mode, num=num,  # type: ignore[arg-type]
                         qualifiers=q, warnings=warnings, vtype=vtype)
