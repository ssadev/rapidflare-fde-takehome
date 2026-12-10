"""Deterministic value normalisation (docs/normalization_rules.md).

``normalize_row`` turns one raw table row into a ``ProductSpecification``. Parsers
are pure functions that raise ``ParseError``. On failure the row is still kept,
with its raw value and a ``VALUE_PARSE_FAILED`` warning. Nothing is guessed or
filled in.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

from rapidflare_fde.catalog.schema import (
    AttributeDefinition,
    Mode,
    ProductSpecification,
    Provenance,
    ValueType,
)
from rapidflare_fde.ingestion import issues as codes
from rapidflare_fde.ingestion.attribute_registry import resolve_label, unmapped_key
from rapidflare_fde.ingestion.issues import IssueDraft


class ParseError(ValueError):
    pass


# --------------------------------------------------------------------------- text

_MINUS = "−"  # Unicode minus sign


def clean(text: str) -> str:
    """G1/G2: join wrapped lines, normalise NBSP, collapse whitespace."""
    return " ".join(text.replace(" ", " ").split())


# ------------------------------------------------------------------------- units

_UNIT_CANON = {
    "°c": "°C", "c": "°C", "gb": "GB", "gb/s": "GB/s", "tops": "TOPS",
    "tflops": "TFLOPS", "gflops": "GFLOPS", "w": "W", "v": "V", "vdc": "V",
    "g": "g", "kg": "kg", "mm": "mm", "gbps": "Gbps", "%": "%",
}


def canon_unit(unit: str | None) -> str | None:
    if unit is None:
        return None
    u = clean(unit).replace("° C", "°C")
    return _UNIT_CANON.get(u.casefold(), u)


# ----------------------------------------------------------------------- numbers

# G5: thousands separators only in the strict \d{1,3}(,\d{3})+ form; G8: leading sign.
_NUM = r"[-+−]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_NUMBER_RE = re.compile(rf"^({_NUM})\s*(.*)$")
_RANGE_RE = re.compile(rf"^({_NUM})\s*(?:[–—]|-(?=\s*[\d+\-−]))\s*({_NUM})\s*(.*)$")


def to_number(token: str) -> int | float:
    """G5/G6: '1,792' -> 1792 (int), '204.8' -> 204.8, '-25' -> -25."""
    t = token.replace(_MINUS, "-").replace(",", "").lstrip("+")
    return float(t) if "." in t else int(t)


def parse_number(text: str) -> tuple[int | float, str | None]:
    m = _NUMBER_RE.match(clean(text))
    if not m:
        raise ParseError(f"not a number: {text!r}")
    unit = m.group(2).strip() or None
    # A unit must start like a unit. This rejects ranges ('15–40 W') and malformed
    # numbers ('1,79,2') instead of reading the leftover text as a unit.
    if unit and not re.match(r"^[A-Za-z%°µ/]", unit):
        raise ParseError(f"not a single number: {text!r}")
    return to_number(m.group(1)), canon_unit(unit)


def parse_range(text: str) -> tuple[float, float, str | None]:
    """G7: '15–40 W', '40-130 W', '7.5–15 W', '-20–60 °C'."""
    m = _RANGE_RE.match(clean(text))
    if not m:
        raise ParseError(f"not a range: {text!r}")
    lo, hi = to_number(m.group(1)), to_number(m.group(2))
    if lo > hi:
        raise ParseError(f"range inverted: {text!r}")
    return lo, hi, canon_unit(m.group(3).strip() or None)


def parse_bool(text: str) -> bool:
    """G9: 'Yes' -> True, 'No' -> False, anything else fails (never defaults to False)."""
    t = clean(text).casefold()
    if t == "yes":
        return True
    if t == "no":
        return False
    raise ParseError(f"not a yes/no value: {text!r}")


def parse_list(text: str) -> list[str]:
    """G10: comma-separated, order and case kept."""
    items = [clean(p) for p in clean(text).split(",")]
    items = [p for p in items if p]
    if not items:
        raise ParseError(f"empty list: {text!r}")
    return items


_DIMS_RE = re.compile(
    r"^(\d+(?:\.\d+)?)\s*[×xX]\s*(\d+(?:\.\d+)?)(?:\s*[×xX]\s*(\d+(?:\.\d+)?))?\s*(mm)?$"
)


def parse_dimensions(text: str) -> tuple[list[float], str | None]:
    """'243.19 × 112.4 × 56.88 mm' -> [243.19, 112.4, 56.88] in printed order."""
    m = _DIMS_RE.match(clean(text))
    if not m:
        raise ParseError(f"not dimensions: {text!r}")
    parts = [float(g) for g in m.groups()[:3] if g is not None]
    return parts, canon_unit(m.group(4))


_FORM_FACTOR_RE = re.compile(
    r"^(\d+)-pin\s+(.+?)\s*\((\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)\s*mm\)$", re.IGNORECASE
)


def parse_form_factor(text: str) -> tuple[list[float], dict[str, str]]:
    """'699-pin B2B (100x87mm)' -> ([100, 87], {pins: 699, connector: B2B})."""
    m = _FORM_FACTOR_RE.match(clean(text))
    if not m:
        raise ParseError(f"not a form factor: {text!r}")
    return [float(m.group(3)), float(m.group(4))], {"pins": m.group(1), "connector": m.group(2)}


def parse_ethernet_speed(text: str) -> float | int:
    """'1GbE' -> 1, '25GbE' -> 25, '2.5GbE' -> 2.5 (Gbps)."""
    t = clean(text)
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(?:GbE|GigE|GE|Gbps|Gb/s)$", t, re.IGNORECASE)
    if not m:
        raise ParseError(f"not an Ethernet speed: {text!r}")
    return to_number(m.group(1))


_PRECISION_RE = re.compile(r"^(INT4|INT8|FP4|FP8|FP16|BF16|FP32|TF32)\b", re.IGNORECASE)


def parse_perf_basis(text: str) -> dict[str, str]:
    """'INT8 TOPS (sparse, Base)' -> precision=INT8, sparsity=sparse, basis_mode=Base."""
    t = clean(text)
    q: dict[str, str] = {}
    if m := _PRECISION_RE.match(t):
        q["precision"] = m.group(1).upper()
    paren = " ".join(re.findall(r"\(([^)]*)\)", t)).casefold()
    tokens = {tok.strip() for tok in re.split(r"[,\s]+", paren) if tok.strip()}
    if "sparse" in tokens:
        q["sparsity"] = "sparse"
    elif "dense" in tokens:
        q["sparsity"] = "dense"
    if "base" in tokens:
        q["basis_mode"] = "Base"
    elif "super" in tokens:
        q["basis_mode"] = "Super"
    return q


_PCT = r"(\d+(?:\.\d+)?)\s*%"


def parse_humidity(text: str) -> dict[str, str]:
    """'10%~90%, non-condensing' -> rh_min=10, rh_max=90; '95% @ 40 °C' -> rh_max=95."""
    t = clean(text)
    if m := re.search(rf"{_PCT}\s*~\s*{_PCT}", t):
        return {"rh_min": m.group(1), "rh_max": m.group(2)}
    if m := re.match(rf"^{_PCT}", t):
        return {"rh_max": m.group(1)}
    return {}


def parse_sdk(text: str) -> dict[str, str]:
    m = re.search(r"JetPack\s+(\d+(?:\.\d+)*)", clean(text), re.IGNORECASE)
    return {"jetpack_version": m.group(1)} if m else {}


# ------------------------------------------------------------------ normalisation

@dataclass
class Normalized:
    spec: ProductSpecification
    issues: list[IssueDraft] = field(default_factory=list)


@dataclass
class _Values:
    num: int | float | None = None
    lo: float | None = None
    hi: float | None = None
    flag: bool | None = None
    text: str | None = None
    items: list[str] | None = None
    parts: list[float] | None = None
    unit: str | None = None
    qualifiers: dict[str, str] = field(default_factory=dict)


# Key-specific parsers override the generic value_type parser.
_KEY_PARSERS: dict[str, Callable[[str, _Values], None]] = {}


def _key_parser(key: str):
    def deco(fn: Callable[[str, _Values], None]):
        _KEY_PARSERS[key] = fn
        return fn
    return deco


@_key_parser("max_ethernet_speed")
def _eth(raw: str, v: _Values) -> None:
    v.num, v.unit = parse_ethernet_speed(raw), "Gbps"


@_key_parser("ai_perf_basis")
def _basis(raw: str, v: _Values) -> None:
    v.text, v.qualifiers = clean(raw), parse_perf_basis(raw)


@_key_parser("humidity_rating")
def _humidity(raw: str, v: _Values) -> None:
    v.text, v.qualifiers = clean(raw), parse_humidity(raw)
    if v.qualifiers:
        v.unit = "%RH"


@_key_parser("sdk_support")
def _sdk(raw: str, v: _Values) -> None:
    v.text, v.qualifiers = clean(raw), parse_sdk(raw)


def _parse_generic(d: AttributeDefinition, raw: str, v: _Values) -> None:
    match d.value_type:
        case ValueType.INTEGER:
            num, v.unit = parse_number(raw)
            if not isinstance(num, int):
                raise ParseError(f"expected an integer: {raw!r}")
            v.num = num
        case ValueType.NUMBER:
            v.num, v.unit = parse_number(raw)
        case ValueType.RANGE:
            v.lo, v.hi, v.unit = parse_range(raw)
        case ValueType.BOOLEAN:
            v.flag = parse_bool(raw)
        case ValueType.ENUM | ValueType.TEXT:
            v.text = clean(raw)
        case ValueType.LIST:
            v.items = parse_list(raw)
        case ValueType.DIMENSIONS:
            v.parts, v.unit = parse_dimensions(raw)
        case ValueType.FORM_FACTOR:
            v.parts, v.qualifiers = parse_form_factor(raw)
            v.unit = "mm"


def _resolve_unit(
    d: AttributeDefinition, v: _Values, label_unit: str | None, key: str
) -> list[IssueDraft]:
    """G4/G13: reconcile value unit, label unit and canonical unit. Convert only via aliases."""
    out: list[IssueDraft] = []
    canonical = d.canonical_unit
    lu, vu = canon_unit(label_unit), v.unit
    if lu and vu and lu != vu:
        out.append(IssueDraft(codes.UNIT_MISMATCH,
                              f"label unit {lu!r} differs from value unit {vu!r}",
                              attribute_key=key, details={"label_unit": lu, "value_unit": vu}))
    unit = vu or lu
    if canonical is None:
        v.unit = unit
        return out
    if unit is None:
        v.unit = canonical
        if d.value_type in (ValueType.NUMBER, ValueType.RANGE):
            out.append(IssueDraft(codes.UNIT_ASSUMED,
                                  f"no unit printed; canonical unit {canonical!r} assumed",
                                  attribute_key=key))
        return out
    if unit == canonical:
        v.unit = unit
        return out
    if unit in d.unit_aliases:
        factor = d.unit_aliases[unit]
        if v.num is not None:
            v.num = round(v.num * factor, 9)
        if v.lo is not None and v.hi is not None:
            v.lo, v.hi = round(v.lo * factor, 9), round(v.hi * factor, 9)
        v.qualifiers["converted_from"] = unit
        v.unit = canonical
        return out
    out.append(IssueDraft(codes.UNIT_MISMATCH,
                          f"unit {unit!r} is not the canonical unit {canonical!r}; kept as printed",
                          attribute_key=key, details={"unit": unit, "canonical": canonical}))
    v.unit = unit
    return out


def normalize_row(
    *,
    product_id: str,
    spec_group: str,
    attribute_raw: str,
    value_raw: str,
    provenance: Provenance,
    mode: Mode | None = None,
    definition: AttributeDefinition | None = None,
) -> Normalized:
    """Normalise one raw (group, label, value) row.

    ``definition``/``mode`` may be passed directly for summary-derived values.
    Otherwise they are resolved from ``attribute_raw`` via the registry.
    """
    attribute_raw, value_raw = clean(attribute_raw), clean(value_raw)
    spec_group = clean(spec_group)
    label_unit = None
    if definition is None:
        resolved = resolve_label(attribute_raw)
        definition, label_unit = resolved.definition, resolved.label_unit
        mode = mode or resolved.mode
    mode = mode or Mode.BASE

    def build(key: str, vtype: ValueType, v: _Values, warnings: list[str]) -> ProductSpecification:
        return ProductSpecification(
            product_id=product_id, attribute_key=key, mode=mode, spec_group=spec_group,
            attribute_raw=attribute_raw, value_raw=value_raw, value_type=vtype,
            value_num=v.num, value_min=v.lo, value_max=v.hi, value_bool=v.flag,
            value_text=v.text, value_list=v.items, value_parts=v.parts, unit=v.unit,
            qualifiers=v.qualifiers, provenance=provenance, warnings=warnings,
        )

    if definition is None:
        key = unmapped_key(attribute_raw)
        issue = IssueDraft(codes.UNKNOWN_ATTRIBUTE,
                           f"label {attribute_raw!r} is not in the attribute registry; kept as text",
                           attribute_key=key, page=provenance.page,
                           details={"spec_group": spec_group, "label": attribute_raw})
        spec = build(key, ValueType.TEXT, _Values(text=value_raw), [codes.UNKNOWN_ATTRIBUTE])
        return Normalized(spec, [issue])

    key = definition.key
    v = _Values()
    issues: list[IssueDraft] = []
    try:
        parser = _KEY_PARSERS.get(key)
        if parser:
            parser(value_raw, v)
        else:
            _parse_generic(definition, value_raw, v)
    except ParseError as exc:
        issue = IssueDraft(codes.VALUE_PARSE_FAILED, str(exc), attribute_key=key,
                           page=provenance.page, details={"value_raw": value_raw})
        spec = build(key, definition.value_type, _Values(), [codes.VALUE_PARSE_FAILED])
        return Normalized(spec, [issue])

    issues += _resolve_unit(definition, v, label_unit, key)

    if (
        definition.value_type is ValueType.ENUM
        and definition.allowed_values
        and v.text not in definition.allowed_values
    ):
        issues.append(IssueDraft(codes.UNEXPECTED_ENUM_VALUE,
                                 f"{v.text!r} not in allowed values {definition.allowed_values}",
                                 attribute_key=key))

    issues = [
        IssueDraft(i.code, i.message, i.severity, i.attribute_key, i.page or provenance.page,
                   i.details)
        for i in issues
    ]
    warnings = sorted({i.code for i in issues})
    return Normalized(build(key, definition.value_type, v, warnings), issues)
