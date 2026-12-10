"""Catalog validation (docs/extraction_strategy.md section 6).

``validate_catalog`` inspects identities + assembled specifications and returns
``ExtractionIssue`` records. It is **read-only**: no specification or identity
is changed (a test asserts this).

Severity policy
* ERROR   – structurally inconsistent data (bad provenance, dangling references,
            invalid relationships, type/unit inconsistency, invented values).
* WARNING – suspicious values or missing important information.
* INFO    – expected limitations or derived information.

A *missing* specification is never an error and never zero: only attributes
declared ``core_for`` a category are reported (as warnings) when absent.

Ownership: the validator reports UNKNOWN_ATTRIBUTE and VALUE_PARSE_FAILED from
the spec rows themselves. The pipeline therefore drops normaliser drafts with
those codes (``VALIDATOR_OWNED_CODES``) to avoid double reporting.

Plausibility bounds below are physical sanity limits per attribute and unit,
not product data. They catch parsing slips such as a lost decimal point.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Iterable

from rapidflare_fde.catalog.schema import (
    Category,
    ExtractionIssue,
    Mode,
    ModuleRelationship,
    ProductIdentity,
    ProductSpecification,
    Severity,
    SourceRegion,
    ValueType,
)
from rapidflare_fde.ingestion import issues as codes
from rapidflare_fde.ingestion.attribute_registry import REGISTRY
from rapidflare_fde.ingestion.normalizer import clean

# ------------------------------------------------------------------ codes
INVALID_NUMBER = "INVALID_NUMBER"
VALUE_OUT_OF_BOUNDS = "VALUE_OUT_OF_BOUNDS"
RANGE_INVERTED = "RANGE_INVERTED"
SUPER_BELOW_BASE = "SUPER_BELOW_BASE"
IO_COUNT_INCONSISTENT = "IO_COUNT_INCONSISTENT"
DUPLICATE_ATTRIBUTE = "DUPLICATE_ATTRIBUTE"
MISSING_CORE_ATTRIBUTE = "MISSING_CORE_ATTRIBUTE"
PERF_BASIS_NOT_STATED = "PERF_BASIS_NOT_STATED"
MISSING_PROVENANCE = "MISSING_PROVENANCE"
PROVENANCE_FILE_MISMATCH = "PROVENANCE_FILE_MISMATCH"
PAGE_OUT_OF_RANGE = "PAGE_OUT_OF_RANGE"
VALUE_NOT_ON_PAGE = "VALUE_NOT_ON_PAGE"
UNREGISTERED_KEY = "UNREGISTERED_KEY"
VALUE_TYPE_MISMATCH = "VALUE_TYPE_MISMATCH"
UNIT_INCONSISTENT = "UNIT_INCONSISTENT"
VALUE_INVENTED = "VALUE_INVENTED"
ORPHAN_SPECIFICATION = "ORPHAN_SPECIFICATION"
INVALID_PRODUCT_REFERENCE = "INVALID_PRODUCT_REFERENCE"
INVALID_MODULE_RELATIONSHIP = "INVALID_MODULE_RELATIONSHIP"
MODULE_FAMILY_MISMATCH = "MODULE_FAMILY_MISMATCH"
LINKED_MODULE_MEMORY_MISMATCH = "LINKED_MODULE_MEMORY_MISMATCH"
FAMILY_CANDIDATE_DIFFERS = "FAMILY_CANDIDATE_DIFFERS"
DUPLICATE_PRODUCT = "DUPLICATE_PRODUCT"
DUPLICATE_SOURCE_FILE = "DUPLICATE_SOURCE_FILE"
NO_SPECIFICATIONS = "NO_SPECIFICATIONS"

VALIDATOR_OWNED_CODES = frozenset({codes.UNKNOWN_ATTRIBUTE, codes.VALUE_PARSE_FAILED})

# key -> (min, max) in the canonical unit. Applies to value_num, value_min/max, value_parts.
BOUNDS: dict[str, tuple[float, float]] = {
    "memory_capacity": (0.5, 1024), "memory_bandwidth": (1, 2000),
    "onboard_storage": (1, 100_000), "cpu_cores": (1, 256), "gpu_cuda_cores": (1, 50_000),
    "gpu_tensor_cores": (0, 5_000), "nvdla_engines": (0, 16),
    "ai_perf_tops": (0.1, 100_000), "fp4_tflops": (0.1, 100_000),
    "fp32_tflops": (0.01, 1_000), "fp16_tflops": (0.01, 10_000),
    "power_envelope": (0.5, 1_000), "power_input_voltage": (1, 60),
    "max_power_consumption": (1, 2_000), "poe_power_budget": (1, 1_000),
    "module_ttp_max": (0, 150), "module_tj_max": (50, 150),
    "device_op_temp_max": (0, 100), "device_op_temp_min": (-60, 40),
    "weight": (1, 50_000), "dimensions": (1, 2_000), "form_factor": (10, 300),
    "max_ethernet_speed": (0.01, 800), "pcie_max_gen": (1, 7),
    "lifecycle_until": (2000, 2100), "list_price_usd": (1, 1_000_000),
    **{k: (0, 64) for k in (
        "usb_ports", "ethernet_ports", "poe_ports", "can_ports", "serial_ports", "m2_slots",
        "mpcie_slots", "dio_channels_total", "di_channels", "do_channels",
        "camera_inputs_mipi", "camera_inputs_gmsl", "sfp_qsfp_ports", "drive_bays_2_5in")},
}

# base/super pairs where Super must not be lower than base
SUPER_MONOTONIC = ("ai_perf_tops", "fp32_tflops", "memory_bandwidth", "power_envelope")

_ACTION = {
    VALUE_OUT_OF_BOUNDS: "Check the value against the datasheet page; fix the parser if a digit or "
                         "decimal point was lost.",
    RANGE_INVERTED: "Check both values in the datasheet.",
    SUPER_BELOW_BASE: "Check that base and Super-mode rows were not swapped.",
    IO_COUNT_INCONSISTENT: "Check the I/O section of the datasheet.",
    DUPLICATE_ATTRIBUTE: "Check the datasheet. If both rows are genuine, add a qualifier or a new key.",
    MISSING_CORE_ATTRIBUTE: "Confirm the datasheet omits it; if so, ask the manufacturer.",
    PERF_BASIS_NOT_STATED: "Do not compare this TOPS figure as like-for-like without a stated basis.",
    codes.UNKNOWN_ATTRIBUTE: "Add the label to the attribute registry.",
    codes.VALUE_PARSE_FAILED: "Add a parser rule for this value format, or correct the source.",
    VALUE_NOT_ON_PAGE: "Re-check extraction for this page; provenance is not trustworthy.",
    INVALID_PRODUCT_REFERENCE: "Fix module linking; references must point to catalog modules.",
    LINKED_MODULE_MEMORY_MISMATCH: "Verify which module variant the system uses.",
    FAMILY_CANDIDATE_DIFFERS: "Do not treat the candidate as this system's module.",
}


@dataclass(frozen=True)
class ValidationInput:
    identities: list[ProductIdentity]
    specs: list[ProductSpecification]
    page_counts: dict[str, int | None]                  # source_file -> pages
    page_texts: dict[str, dict[int, str]] | None = None  # source_file -> page -> text
    summaries: dict[str, str | None] | None = None       # source_file -> summary text
    failed_files: frozenset[str] = frozenset()


class _Collector:
    def __init__(self) -> None:
        self.items: list[ExtractionIssue] = []
        self._seq: Counter[str] = Counter()

    def add(self, code: str, severity: Severity, message: str, *, product_id: str | None = None,
            source_file: str | None = None, page: int | None = None,
            attribute_key: str | None = None, details: dict[str, str] | None = None,
            action: str | None = None) -> None:
        scope = product_id or "-"
        self._seq[(scope, code)] += 1  # type: ignore[index]
        self.items.append(ExtractionIssue(
            issue_id=f"V:{scope}:{code}:{self._seq[(scope, code)]}",  # type: ignore[index]
            severity=severity, code=code, product_id=product_id, source_file=source_file,
            page=page, attribute_key=attribute_key, message=message,
            suggested_action=action if action is not None else _ACTION.get(code),
            details=details or {},
        ))


def _numbers(s: ProductSpecification) -> Iterable[float]:
    for v in (s.value_num, s.value_min, s.value_max):
        if v is not None:
            yield v
    yield from s.value_parts or []


def _fmt(v: float) -> str:
    return f"{v:g}"


# ======================================================================= checks

def _check_spec(c: _Collector, s: ProductSpecification, inp: ValidationInput,
                ident: ProductIdentity | None) -> None:
    p = s.provenance
    kw = dict(product_id=s.product_id, source_file=p.source_file, page=p.page,
              attribute_key=s.attribute_key)

    # --- provenance (5)
    if not p.source_file or p.page < 1:
        c.add(MISSING_PROVENANCE, Severity.ERROR, "specification has no file/page", **kw)
    if ident and p.source_file != ident.source_file:
        c.add(PROVENANCE_FILE_MISMATCH, Severity.ERROR,
              f"cites {p.source_file!r} but the product comes from {ident.source_file!r}", **kw)
    pages = inp.page_counts.get(p.source_file)
    if pages is not None and p.page > pages:
        c.add(PAGE_OUT_OF_RANGE, Severity.ERROR, f"cites page {p.page} of a {pages}-page PDF", **kw)
    if p.region is SourceRegion.TABLE and inp.page_texts is not None:
        text = inp.page_texts.get(p.source_file, {}).get(p.page)
        if text is not None and clean(s.value_raw) not in text:
            c.add(VALUE_NOT_ON_PAGE, Severity.ERROR,
                  f"value {s.value_raw!r} not found in the text of page {p.page}", **kw)
    if p.region is SourceRegion.SUMMARY and inp.summaries is not None:
        summary = inp.summaries.get(p.source_file) or ""
        if any(part not in summary for part in s.value_raw.split("; ")):
            c.add(VALUE_NOT_ON_PAGE, Severity.ERROR,
                  f"summary value {s.value_raw!r} not found in the summary text", **kw)

    # --- registry, type and unit consistency (6)
    d = REGISTRY.get(s.attribute_key)
    if s.attribute_key.startswith("unmapped__"):
        c.add(codes.UNKNOWN_ATTRIBUTE, Severity.WARNING,
              f"label {s.attribute_raw!r} is not in the attribute registry; kept as text",
              details={"spec_group": s.spec_group, "value_raw": s.value_raw}, **kw)
    elif d is None:
        c.add(UNREGISTERED_KEY, Severity.ERROR,
              f"attribute key {s.attribute_key!r} is neither registered nor unmapped", **kw)
    else:
        allowed = {d.value_type}
        if p.region is SourceRegion.SUMMARY and d.value_type is ValueType.INTEGER:
            allowed.add(ValueType.NUMBER)   # summary claims may print decimals
        if s.value_type not in allowed:
            c.add(VALUE_TYPE_MISMATCH, Severity.ERROR,
                  f"value_type {s.value_type} differs from registry {d.value_type}", **kw)
        if (d.canonical_unit and s.unit and s.unit != d.canonical_unit
                and codes.UNIT_MISMATCH not in s.warnings and not s.parse_failed):
            c.add(UNIT_INCONSISTENT, Severity.ERROR,
                  f"unit {s.unit!r} differs from canonical {d.canonical_unit!r} without a "
                  "UNIT_MISMATCH flag", **kw)

    # --- parse failures (7) and invented values
    if s.parse_failed:
        c.add(codes.VALUE_PARSE_FAILED, Severity.WARNING,
              f"value {s.value_raw!r} could not be parsed; raw text kept",
              details={"value_raw": s.value_raw}, **kw)
        if any(v is not None for v in (s.value_num, s.value_min, s.value_max, s.value_bool,
                                       s.value_text, s.value_list, s.value_parts)):
            c.add(VALUE_INVENTED, Severity.ERROR,
                  "parse failed but a normalised value is present", **kw)

    # --- numeric validity and plausibility (1)
    for v in _numbers(s):
        if not math.isfinite(v):
            c.add(INVALID_NUMBER, Severity.ERROR, f"non-finite number {v!r}", **kw)
    bounds = BOUNDS.get(s.attribute_key)
    if bounds and not s.parse_failed and codes.UNIT_MISMATCH not in s.warnings:
        lo, hi = bounds
        bad = [v for v in _numbers(s) if math.isfinite(v) and not lo <= v <= hi]
        if bad:
            c.add(VALUE_OUT_OF_BOUNDS, Severity.WARNING,
                  f"{', '.join(_fmt(b) for b in bad)} outside plausible range "
                  f"[{_fmt(lo)}, {_fmt(hi)}] {s.unit or ''}".rstrip(),
                  details={"value_raw": s.value_raw}, **kw)

    # --- expected limitation: TOPS without stated precision (info)
    if (s.attribute_key == "ai_perf_tops" and p.region is SourceRegion.TABLE
            and "precision" not in s.qualifiers):
        c.add(PERF_BASIS_NOT_STATED, Severity.INFO,
              f"{s.mode.value}-mode TOPS ({s.value_raw}) has no stated precision/sparsity", **kw)


def _table_index(specs: list[ProductSpecification]
                 ) -> dict[tuple[str, Mode], list[ProductSpecification]]:
    idx: dict[tuple[str, Mode], list[ProductSpecification]] = defaultdict(list)
    for s in specs:
        if s.provenance.region is SourceRegion.TABLE and not s.parse_failed:
            idx[(s.attribute_key, s.mode)].append(s)
    return idx


def _check_product(c: _Collector, ident: ProductIdentity, specs: list[ProductSpecification],
                   inp: ValidationInput) -> None:
    pid, src = ident.product_id, ident.source_file
    idx = _table_index(specs)
    one = lambda k, m=Mode.BASE: idx[(k, m)][0] if idx.get((k, m)) else None  # noqa: E731

    if not specs and src not in inp.failed_files:
        c.add(NO_SPECIFICATIONS, Severity.ERROR, "product has no specifications",
              product_id=pid, source_file=src)

    # --- duplicates (3): same key + mode from the table
    for (key, mode), rows in idx.items():
        if len(rows) > 1:
            values = sorted({r.value_raw for r in rows})
            same = len(values) == 1
            c.add(DUPLICATE_ATTRIBUTE, Severity.INFO if same else Severity.WARNING,
                  f"{key} ({mode.value}) printed {len(rows)} times"
                  + (" with the same value" if same else f" with different values: {values}"),
                  product_id=pid, source_file=src, page=rows[1].provenance.page,
                  attribute_key=key, details={"pages": ", ".join(
                      f"p{r.provenance.page}r{r.provenance.table_row}" for r in rows)})

    # --- missing core attributes (4)
    if ident.category is not None:
        present = {s.attribute_key for s in specs if not s.parse_failed}
        for d in REGISTRY.values():
            if ident.category in d.core_for and d.key not in present:
                c.add(MISSING_CORE_ATTRIBUTE, Severity.WARNING,
                      f"{d.display_name} is not stated in the datasheet "
                      f"(expected for {ident.category.value}); left empty, not zero",
                      product_id=pid, source_file=src, attribute_key=d.key)

    # --- range ordering and cross-field consistency (2)
    tmin, tmax = one("device_op_temp_min"), one("device_op_temp_max")
    if tmin and tmax and tmin.value_num >= tmax.value_num:
        c.add(RANGE_INVERTED, Severity.WARNING,
              f"min operating temp {tmin.value_raw} is not below max {tmax.value_raw}",
              product_id=pid, source_file=src, page=tmax.provenance.page,
              attribute_key="device_op_temp_min")
    for key in SUPER_MONOTONIC:
        b, s = one(key), one(key, Mode.SUPER)
        if not (b and s):
            continue
        bv = b.value_max if b.value_max is not None else b.value_num
        sv = s.value_max if s.value_max is not None else s.value_num
        if bv is not None and sv is not None and sv < bv:
            c.add(SUPER_BELOW_BASE, Severity.WARNING,
                  f"Super-mode {key} ({s.value_raw}) is below base ({b.value_raw})",
                  product_id=pid, source_file=src, page=s.provenance.page, attribute_key=key)
    pairs = [("poe_ports", "ethernet_ports", "PoE ports exceed Ethernet ports")]
    for small, big, msg in pairs:
        a, z = one(small), one(big)
        if a and z and a.value_num > z.value_num:
            c.add(IO_COUNT_INCONSISTENT, Severity.WARNING, f"{msg} ({a.value_num} > {z.value_num})",
                  product_id=pid, source_file=src, page=a.provenance.page, attribute_key=small)
    total, di, do = one("dio_channels_total"), one("di_channels"), one("do_channels")
    if total and di and do and di.value_num + do.value_num != total.value_num:
        c.add(IO_COUNT_INCONSISTENT, Severity.WARNING,
              f"digital in ({di.value_num}) + out ({do.value_num}) != total ({total.value_num})",
              product_id=pid, source_file=src, page=total.provenance.page,
              attribute_key="dio_channels_total")
    slots, layout = one("m2_slots"), one("m2_slot_specs")
    if slots and layout and layout.value_list and slots.value_num != len(layout.value_list):
        c.add(IO_COUNT_INCONSISTENT, Severity.WARNING,
              f"M.2 slot count {slots.value_num} != {len(layout.value_list)} listed key/size entries",
              product_id=pid, source_file=src, page=slots.provenance.page, attribute_key="m2_slots")


def _check_relationships(c: _Collector, ids: dict[str, ProductIdentity],
                         specs_by_pid: dict[str, list[ProductSpecification]]) -> None:
    def memory(pid: str) -> float | None:
        for s in specs_by_pid.get(pid, []):
            if (s.attribute_key == "memory_capacity" and s.mode is Mode.BASE
                    and s.provenance.region is SourceRegion.TABLE and not s.parse_failed):
                return s.value_num
        return None

    for ident in ids.values():
        pid, src, rel = ident.product_id, ident.source_file, ident.module_relationship
        kw = dict(product_id=pid, source_file=src)
        # (9) relationship must agree with the identity fields
        expected_ok = {
            ModuleRelationship.IS_MODULE: ident.category is Category.MODULE,
            ModuleRelationship.LINKED: bool(ident.compute_module and ident.compute_module_product_id),
            ModuleRelationship.NOT_IN_CATALOG: bool(ident.compute_module),
            ModuleRelationship.FAMILY_ONLY: bool(ident.compute_module_family) and not ident.compute_module,
            ModuleRelationship.NOT_STATED: not ident.compute_module and not ident.compute_module_family,
        }[rel]
        if not expected_ok or (ident.category is Category.MODULE and rel is not ModuleRelationship.IS_MODULE):
            c.add(INVALID_MODULE_RELATIONSHIP, Severity.ERROR,
                  f"relationship {rel.value!r} is inconsistent with category/module fields", **kw,
                  attribute_key="compute_module")

        # (8) references must resolve to catalog modules
        refs = ([ident.compute_module_product_id] if ident.compute_module_product_id else []) + \
            list(ident.module_family_candidates)
        for ref in refs:
            target = ids.get(ref)
            if target is None or target.category is not Category.MODULE or ref == pid:
                c.add(INVALID_PRODUCT_REFERENCE, Severity.ERROR,
                      f"reference {ref!r} does not point to another catalog module", **kw,
                      attribute_key="compute_module", details={"reference": ref})

        if rel is ModuleRelationship.LINKED and ident.compute_module_product_id in ids:
            t = ids[ident.compute_module_product_id]
            if (ident.compute_module_family and t.compute_module_family
                    and ident.compute_module_family.casefold() != t.compute_module_family.casefold()):
                c.add(MODULE_FAMILY_MISMATCH, Severity.WARNING,
                      f"family {ident.compute_module_family!r} differs from linked module's "
                      f"{t.compute_module_family!r}", **kw, attribute_key="compute_module_family")
            m_sys, m_mod = memory(pid), memory(t.product_id)
            if m_sys is not None and m_mod is not None and m_sys != m_mod:
                c.add(LINKED_MODULE_MEMORY_MISMATCH, Severity.WARNING,
                      f"system memory {_fmt(m_sys)} GB differs from linked module "
                      f"{t.product_id} ({_fmt(m_mod)} GB)", **kw, attribute_key="memory_capacity")
        if rel is ModuleRelationship.FAMILY_ONLY:
            m_sys = memory(pid)
            for cand in ident.module_family_candidates:
                m_c = memory(cand)
                if m_sys is not None and m_c is not None and m_sys != m_c:
                    c.add(FAMILY_CANDIDATE_DIFFERS, Severity.INFO,
                          f"memory {_fmt(m_sys)} GB differs from same-family candidate {cand} "
                          f"({_fmt(m_c)} GB); the candidate is not this product's module",
                          **kw, attribute_key="memory_capacity", details={"candidate": cand})


# ======================================================================= entry

def validate_catalog(inp: ValidationInput) -> list[ExtractionIssue]:
    """Run all checks. Read-only; returns issues in deterministic order."""
    c = _Collector()
    ids: dict[str, ProductIdentity] = {}
    # (10) catalog-level identity consistency
    for pid, n in Counter(i.product_id for i in inp.identities).items():
        if n > 1:
            c.add(DUPLICATE_PRODUCT, Severity.ERROR, f"product_id {pid!r} appears {n} times",
                  product_id=pid)
    for f, n in Counter(i.source_file for i in inp.identities).items():
        if n > 1:
            c.add(DUPLICATE_SOURCE_FILE, Severity.ERROR, f"{f!r} produced {n} products", source_file=f)
    for i in inp.identities:
        ids.setdefault(i.product_id, i)

    specs_by_pid: dict[str, list[ProductSpecification]] = defaultdict(list)
    for s in inp.specs:
        specs_by_pid[s.product_id].append(s)
        ident = ids.get(s.product_id)
        if ident is None:
            c.add(ORPHAN_SPECIFICATION, Severity.ERROR,
                  f"specification {s.attribute_key!r} belongs to unknown product {s.product_id!r}",
                  product_id=s.product_id, source_file=s.provenance.source_file,
                  page=s.provenance.page, attribute_key=s.attribute_key)
        _check_spec(c, s, inp, ident)

    for pid in sorted(ids):
        _check_product(c, ids[pid], specs_by_pid.get(pid, []), inp)
    _check_relationships(c, ids, specs_by_pid)
    return c.items


def severity_counts(issues: Iterable[ExtractionIssue]) -> dict[str, int]:
    counts = Counter(i.severity.value for i in issues)
    return {s.value: counts.get(s.value, 0) for s in Severity}
