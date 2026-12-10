"""Deterministic catalog query engine (no LLM).

Operations
* ``find_products(query)``                  – resolve a name to products (matched / ambiguous / not found)
* ``get_product(product, attributes=None)``  – specifications with provenance
* ``filter_products(conditions)``            – typed filters; products whose value is *not stated*
                                               are reported separately, never treated as 0/False
* ``compare_products(products, attributes)`` – side-by-side values with comparability notes
* ``list_attributes(query=None)``            – what can be asked, with units and coverage

Every returned value carries its source (PDF, page, table row or summary) or, for
derived identity fields, a derivation note. Values come only from the workbook.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from rapidflare_fde.catalog.catalog_loader import CellSource, LoadedCatalog
from rapidflare_fde.catalog.schema import Mode, ProductSpecification, SourceRegion, ValueType

# ======================================================================= result models


class SourceRef(BaseModel):
    source_file: str | None = None
    page: int | None = None
    table_row: int | None = None
    region: str | None = None
    note: str | None = None


class Value(BaseModel):
    attribute: str
    display_name: str
    mode: str | None = None
    value: Any = None                    # None only inside "not stated" contexts
    value_raw: str | None = None
    unit: str | None = None
    qualifiers: dict[str, str] = Field(default_factory=dict)
    source: SourceRef | None = None


class ProductRef(BaseModel):
    product_id: str
    display_name: str
    category: str | None = None
    manufacturer: str | None = None


class RelatedProduct(BaseModel):
    product: ProductRef
    relation: Literal["uses_as_compute_module", "similar_name"]
    detail: str


class Resolution(BaseModel):
    query: str
    status: Literal["matched", "ambiguous", "not_found"]
    product: ProductRef | None = None
    candidates: list[ProductRef] = Field(default_factory=list)
    related: list[RelatedProduct] = Field(default_factory=list)   # only for not_found
    candidate_key_specs: dict[str, list["Value"]] = Field(default_factory=dict)  # small ambiguities
    message: str


Resolution.model_rebuild()


class ProductDetail(BaseModel):
    resolution: Resolution
    product: dict[str, Any] = Field(default_factory=dict)
    specifications: list[Value] = Field(default_factory=list)
    not_stated: list[str] = Field(default_factory=list)
    unknown_attributes: list[str] = Field(default_factory=list)
    open_issues: list[dict[str, Any]] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


OP_SYMBOLS = {">=": "gte", "=>": "gte", "<=": "lte", "=<": "lte", ">": "gt", "<": "lt",
              "==": "eq", "=": "eq", "!=": "ne", "<>": "ne"}


class Condition(BaseModel):
    attribute: str
    op: Literal["eq", "ne", "gt", "gte", "lt", "lte", "contains", "in", "exists", "not_exists"]
    value: Any = None
    mode: Literal["base", "super"] | None = None

    @field_validator("op", mode="before")
    @classmethod
    def _symbols(cls, v: Any) -> Any:
        """Accept '>=' etc. (LLMs often emit symbols) by mapping them to the named operators."""
        return OP_SYMBOLS.get(v.strip(), v.strip().lower()) if isinstance(v, str) else v


class FilterMatch(BaseModel):
    product: ProductRef
    values: list[Value]


class FilterResult(BaseModel):
    conditions: list[Condition]
    match_count: int
    matches: list[FilterMatch]
    not_stated: list[dict[str, str]] = Field(default_factory=list)
    unknown_attributes: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class CompareRow(BaseModel):
    attribute: str
    display_name: str
    unit: str | None = None
    metric_family: str | None = None
    values: dict[str, Value | None]       # product_id -> value (None = not stated)


class CompareResult(BaseModel):
    products: list[ProductRef]
    rows: list[CompareRow]
    unresolved: list[Resolution] = Field(default_factory=list)
    unknown_attributes: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class AttributeInfo(BaseModel):
    attribute: str
    display_name: str
    kind: Literal["column", "specification"]
    unit: str | None = None
    value_type: str | None = None
    metric_family: str | None = None
    coverage: int
    description: str | None = None


# ======================================================================= attribute resolution

NUMERIC = {ValueType.INTEGER.value, ValueType.NUMBER.value, ValueType.RANGE.value}

# Natural-language aliases -> Products column (or spec key). Rules about words, not products.
ALIASES: dict[str, str] = {
    "ram": "memory_gb", "memory": "memory_gb", "memory size": "memory_gb", "dram": "memory_gb",
    "bandwidth": "memory_bw_gbps", "memory bandwidth": "memory_bw_gbps",
    "tops": "ai_tops", "ai performance": "ai_tops", "ai tops": "ai_tops", "int8 tops": "ai_tops",
    "super tops": "ai_tops_super", "fp4": "fp4_tflops", "fp32": "fp32_tflops", "fp16": "fp16_tflops",
    "power": "power_max_w", "tdp": "power_max_w", "max power": "power_max_w",
    "min power": "power_min_w", "input voltage": "input_v_max",
    "operating temperature": "op_temp_min_c", "min temperature": "op_temp_min_c",
    "max temperature": "op_temp_max_c", "cuda": "cuda_cores", "cuda cores": "cuda_cores",
    "tensor cores": "tensor_cores", "cpu": "cpu_cores", "gpu": "gpu_architecture",
    "architecture": "gpu_architecture", "lifecycle": "lifecycle_status", "status": "lifecycle_status",
    "price": "list_price_usd", "poe": "poe_ports", "ethernet": "ethernet_ports", "usb": "usb_ports",
    "weight": "weight_g", "storage": "storage_gb", "module": "compute_module",
    "family": "module_family", "jetpack": "sdk_support", "sdk": "sdk_support",
    "ip rating": "ip_rating", "camera": "camera_inputs_mipi", "gmsl": "camera_inputs_gmsl",
    "hdmi": "has_hdmi", "displayport": "has_displayport", "wifi": "has_wifi_bt",
    "wi-fi": "has_wifi_bt", "bluetooth": "has_wifi_bt", "can": "can_ports", "can bus": "has_can",
    "cooling": "cooling", "fanless": "cooling", "certification": "certifications",
}


# Broad topics users ask about -> concrete attributes (expanded in lookup/compare only).
ATTRIBUTE_GROUPS: dict[str, list[str]] = {
    "performance": ["ai_tops", "ai_tops_super", "ai_tops_basis", "fp4_tflops", "fp32_tflops",
                    "fp32_tflops_super", "fp16_tflops", "gpu_architecture", "cuda_cores",
                    "tensor_cores", "nvdla_engines", "cpu_cores", "cpu_type"],
    "memory": ["memory_gb", "memory_type", "memory_bw_gbps", "memory_bw_super_gbps", "storage_gb"],
    "power": ["power_min_w", "power_max_w", "power_super_min_w", "power_super_max_w",
              "input_v_min", "input_v_max", "max_power_w"],
    "connectivity": ["ethernet_ports", "max_ethernet_gbps", "poe_ports", "poe_standard", "usb_ports",
                     "can_ports", "serial_ports", "sfp_qsfp_ports", "has_wifi_bt", "cellular",
                     "has_hdmi", "has_displayport", "camera_inputs_mipi", "camera_inputs_gmsl",
                     "m2_slots", "pcie_max_gen"],
    "thermal": ["op_temp_min_c", "op_temp_max_c", "module_ttp_max_c", "module_tj_max_c", "cooling"],
    "mechanical": ["form_factor", "dimensions_mm", "weight_g", "ip_rating", "mounting"],
}
ATTRIBUTE_GROUPS["io"] = ATTRIBUTE_GROUPS["i/o"] = ATTRIBUTE_GROUPS["interfaces"] = ATTRIBUTE_GROUPS["connectivity"]
ATTRIBUTE_GROUPS["temperature"] = ATTRIBUTE_GROUPS["thermal"]


def expand_groups(names: list[str]) -> list[str]:
    """Replace group words ('performance', 'connectivity', ...) by their member attributes."""
    out: list[str] = []
    for n in names:
        for m in ATTRIBUTE_GROUPS.get(n.strip().casefold(), [n]):
            if m not in out:
                out.append(m)
    return out


@dataclass(frozen=True)
class AttrRef:
    name: str                       # canonical name returned to callers
    kind: Literal["column", "spec"]
    key: str | None = None          # spec attribute_key (for kind=spec, or column backed by a key)
    mode: Mode = Mode.BASE
    bound: str | None = None        # "min"/"max" for range-backed columns


def _norm(text: str) -> str:
    t = text.casefold().replace("_", " ").replace("-", " ")
    t = re.sub(r"(\d)\s+(gb|w|v)\b", r"\1\2", t)
    return " ".join(re.findall(r"[a-z0-9.]+", t))


def _tokens(text: str) -> list[str]:
    return _norm(text).split()


class CatalogQueryEngine:
    def __init__(self, catalog: LoadedCatalog):
        self.catalog = catalog
        self.rows = {p["product_id"]: p for p in catalog.products}
        self.cell_sources = catalog.product_sources
        self.specs_by_pid: dict[str, list[ProductSpecification]] = {}
        for s in catalog.specs:
            self.specs_by_pid.setdefault(s.product_id, []).append(s)
        self.attr_rows = {a["attribute_key"]: a for a in catalog.attributes}
        self.columns = [c for c in catalog.product_columns if c]
        self._col_backing = self._column_backing()
        self._index = self._build_attr_index()
        self.issues_by_pid: dict[str, list[dict[str, Any]]] = {}
        for i in catalog.issues:
            if i.get("product_id"):
                self.issues_by_pid.setdefault(i["product_id"], []).append(i)

    # ------------------------------------------------------------------ metadata

    def _column_backing(self) -> dict[str, tuple[str, Mode, str | None]]:
        """Products column -> (spec key, mode, bound), from the Attributes sheet."""
        out: dict[str, tuple[str, Mode, str | None]] = {}
        for key, a in self.attr_rows.items():
            for col in (a.get("products_column") or "").split("; "):
                if not col:
                    continue
                mode = Mode.SUPER if "_super" in col else Mode.BASE
                bound = "min" if re.search(r"_min(_|$)", col) else "max" if re.search(r"_max(_|$)", col) else None
                if a.get("value_type") != ValueType.RANGE.value:
                    bound = None
                out[col] = (key, mode, bound)
        return out

    def _build_attr_index(self) -> dict[str, AttrRef]:
        idx: dict[str, AttrRef] = {}
        for col in self.columns:
            key, mode, bound = self._col_backing.get(col, (None, Mode.BASE, None))
            idx[_norm(col)] = AttrRef(col, "column", key, mode, bound)
        for key, a in self.attr_rows.items():
            if a.get("products_column"):
                continue                       # reachable through its column
            ref = AttrRef(key, "spec", key)
            idx.setdefault(_norm(key), ref)
            idx.setdefault(_norm(str(a.get("display_name") or key)), ref)
        for key, a in self.attr_rows.items():
            if a.get("products_column"):
                first = a["products_column"].split("; ")[0]
                idx.setdefault(_norm(key), idx[_norm(first)])
                idx.setdefault(_norm(str(a.get("display_name") or key)), idx[_norm(first)])
        for alias, target in ALIASES.items():
            if _norm(target) in idx:
                idx.setdefault(_norm(alias), idx[_norm(target)])
        return idx

    def resolve_attribute(self, name: str, mode: str | None = None) -> AttrRef | None:
        ref = self._index.get(_norm(name))
        if ref is None:
            return None
        if mode == "super" and ref.mode is not Mode.SUPER and ref.key:
            # Super counterpart: the column backed by the same key + bound in super mode.
            for col, (key, m, bound) in self._col_backing.items():
                if key == ref.key and m is Mode.SUPER and bound == ref.bound:
                    return self._index[_norm(col)]
            return AttrRef(ref.key, "spec", ref.key, Mode.SUPER)
        return ref

    def _display(self, ref: AttrRef) -> tuple[str, str | None, str | None, str | None]:
        """(display name, unit, metric_family, value_type) for an attribute."""
        a = self.attr_rows.get(ref.key or "") or {}
        name = a.get("display_name") or ref.name
        if ref.kind == "column":
            extra = [x for x in (("super mode" if ref.mode is Mode.SUPER else None), ref.bound) if x]
            name = f"{name} ({', '.join(extra)})" if extra else name
        return name, a.get("canonical_unit"), a.get("metric_family"), a.get("value_type")

    # ------------------------------------------------------------------ products

    def _ref(self, pid: str) -> ProductRef:
        r = self.rows[pid]
        return ProductRef(product_id=pid, display_name=r["display_name"],
                          category=r.get("category"), manufacturer=r.get("manufacturer"))

    def find_products(self, query: str) -> Resolution:
        q = _norm(query)
        if not q:
            return Resolution(query=query, status="not_found", message="empty product query")
        exact = [pid for pid, r in self.rows.items()
                 if q in {_norm(pid), _norm(r["product_name"] or ""), _norm(r["display_name"] or "")}]
        if len(exact) == 1:
            return Resolution(query=query, status="matched", product=self._ref(exact[0]),
                              message="exact match")
        qt = set(q.split())
        partial = sorted(pid for pid, r in self.rows.items()
                         if qt <= set(_tokens(f"{r['display_name']} {pid}")))
        if len(partial) == 1:
            return Resolution(query=query, status="matched", product=self._ref(partial[0]),
                              message="unique partial match")
        if partial:
            res = Resolution(query=query, status="ambiguous",
                             candidates=[self._ref(p) for p in partial],
                             message=f"{len(partial)} products match {query!r}; specify one")
            if len(partial) <= self.MAX_CANDIDATES_WITH_SPECS:
                res.candidate_key_specs = {p: self._key_specs(p) for p in partial}
                res.message += "; key specs for each candidate are included"
            return res
        related = self._related(q)
        msg = f"no catalog product matches {query!r}"
        if related:
            msg += "; see related for products that mention it or have similar names"
        return Resolution(query=query, status="not_found", related=related, message=msg)

    MAX_CANDIDATES_WITH_SPECS = 3
    KEY_SPECS = ["category", "memory_gb", "memory_type", "ai_tops", "ai_tops_super", "ai_tops_basis",
                 "fp4_tflops", "fp32_tflops", "fp32_tflops_super", "gpu_architecture", "cuda_cores",
                 "cpu_cores", "power_min_w", "power_max_w", "power_super_max_w", "op_temp_min_c",
                 "op_temp_max_c", "lifecycle_status"]

    def _key_specs(self, pid: str) -> list[Value]:
        """Stated key values (with sources) for a candidate; nothing is filled in."""
        out = []
        for name in self.KEY_SPECS:
            ref = self.resolve_attribute(name)
            v = self.value_of(pid, ref) if ref else None
            if v is not None:
                out.append(v)
        return out

    def _with_super(self, refs: list[AttrRef]) -> list[AttrRef]:
        """Add the Super-mode counterpart after each base attribute that has one."""
        out: list[AttrRef] = []
        for ref in refs:
            out.append(ref)
            if ref.key and ref.mode is Mode.BASE:
                sup = self.resolve_attribute(ref.name, "super")
                if sup and sup.mode is Mode.SUPER and sup.kind == "column" and sup not in refs:
                    out.append(sup)
        return list(dict.fromkeys(out))

    def _related(self, q: str) -> list[RelatedProduct]:
        """For a name not in the catalog: systems that name it as their compute module, and
        products whose names share all but one of the query's tokens."""
        qt = set(q.split())
        out: list[RelatedProduct] = []
        for pid in sorted(self.rows):
            module = self.rows[pid].get("compute_module")
            if module and (qt <= set(_tokens(module)) or _norm(module) == q):
                out.append(RelatedProduct(product=self._ref(pid), relation="uses_as_compute_module",
                                          detail=f"compute_module = {module!r} "
                                          f"(module_relationship = {self.rows[pid].get('module_relationship')})"))
        if len(qt) >= 2:
            for pid in sorted(self.rows):
                name_t = set(_tokens(self.rows[pid]["display_name"]))
                shared = qt & name_t
                if len(shared) >= len(qt) - 1 and not any(r.product.product_id == pid for r in out):
                    out.append(RelatedProduct(product=self._ref(pid), relation="similar_name",
                                              detail=f"shares {sorted(shared)}; differs from the query"))
        return out

    # ------------------------------------------------------------------ values

    @staticmethod
    def _source_from_spec(s: ProductSpecification) -> SourceRef:
        p = s.provenance
        return SourceRef(source_file=p.source_file, page=p.page, table_row=p.table_row,
                         region=p.region.value)

    @staticmethod
    def _source_from_cell(c: CellSource | None) -> SourceRef | None:
        return SourceRef(**c.as_dict()) if c else None

    @staticmethod
    def _spec_value(s: ProductSpecification) -> Any:
        match s.value_type:
            case ValueType.INTEGER | ValueType.NUMBER:
                return s.value_num
            case ValueType.RANGE:
                return {"min": s.value_min, "max": s.value_max}
            case ValueType.BOOLEAN:
                return s.value_bool
            case ValueType.LIST:
                return s.value_list
            case ValueType.ENUM | ValueType.TEXT:
                return s.value_text
        return s.value_raw

    def _usable_spec(self, pid: str, key: str, mode: Mode) -> ProductSpecification | None:
        cands = [s for s in self.specs_by_pid.get(pid, []) if s.attribute_key == key
                 and s.mode is mode and not s.parse_failed
                 and "SUMMARY_TABLE_CONFLICT" not in s.warnings]
        cands.sort(key=lambda s: s.provenance.region is not SourceRegion.TABLE)
        return cands[0] if cands else None

    def value_of(self, pid: str, ref: AttrRef) -> Value | None:
        """The stated value of an attribute for a product, or None if not stated."""
        name, unit, _, _ = self._display(ref)
        if ref.kind == "column":
            v = self.rows[pid].get(ref.name)
            if v is None:
                return None
            spec = self._usable_spec(pid, ref.key, ref.mode) if ref.key else None
            return Value(
                attribute=ref.name, display_name=name, mode=ref.mode.value if ref.key else None,
                value=v, value_raw=spec.value_raw if spec else None,
                unit=spec.unit if spec and spec.unit else unit,
                qualifiers=dict(spec.qualifiers) if spec else {},
                source=self._source_from_cell(self.cell_sources.get(pid, {}).get(ref.name)),
            )
        s = self._usable_spec(pid, ref.key, ref.mode)  # type: ignore[arg-type]
        if s is None:
            return None
        return Value(attribute=ref.name, display_name=name, mode=s.mode.value,
                     value=self._spec_value(s), value_raw=s.value_raw, unit=s.unit or unit,
                     qualifiers=dict(s.qualifiers), source=self._source_from_spec(s))

    def _comparability_notes(self, refs: list[AttrRef], pids: list[str]) -> list[str]:
        notes = []
        if any(r.key == "ai_perf_tops" for r in refs):
            bases = {pid: self.rows[pid].get("ai_tops_basis") for pid in pids}
            stated = {b for b in bases.values() if b}
            if len(stated) > 1 or (stated and None in bases.values()) or not stated:
                desc = "; ".join(f"{pid}: {b or 'not stated'}" for pid, b in bases.items())
                notes.append("TOPS figures are only like-for-like when precision/sparsity match. "
                             f"Stated bases: {desc}.")
        families = {self._display(r)[2] for r in refs} - {None}
        perf = {f for f in families if f in {"ai_tops", "fp4_tflops", "fp32_tflops", "fp16_tflops"}}
        if len(perf) > 1:
            notes.append(f"Different performance metrics ({', '.join(sorted(perf))}) are not "
                         "comparable with each other; compare within one metric only.")
        temps = {f for f in families if f and f.startswith("temp_")}
        if len(temps) > 1:
            notes.append("Module TTP, junction (Tj) and device operating temperatures are different "
                         "limits and must not be compared with each other.")
        if any(r.mode is Mode.SUPER for r in refs):
            notes.append("Super-mode values apply only in Super mode; base values are listed separately.")
        return notes

    # ------------------------------------------------------------------ operations

    def get_product(self, product: str, attributes: list[str] | None = None) -> ProductDetail:
        res = self.find_products(product)
        if res.status != "matched":
            return ProductDetail(resolution=res)
        pid = res.product.product_id  # type: ignore[union-attr]
        row = self.rows[pid]
        identity_cols = ["product_id", "display_name", "manufacturer", "category", "device_type",
                         "compute_platform", "module_family", "compute_module",
                         "compute_module_product_id", "module_relationship",
                         "module_family_candidates", "lifecycle_status", "lifecycle_until",
                         "ai_tops_basis", "summary", "source_file", "pages"]
        detail = ProductDetail(resolution=res,
                               product={c: row[c] for c in identity_cols if row.get(c) is not None})
        if attributes:
            refs, unknown = [], []
            for a in expand_groups(attributes):
                ref = self.resolve_attribute(a)
                (refs.append(ref) if ref else unknown.append(a))
            detail.unknown_attributes = unknown
            requested = set(refs)
            for ref in self._with_super(refs):
                v = self.value_of(pid, ref)
                if v:
                    detail.specifications.append(v)
                elif ref in requested:          # auto-added Super rows only when stated
                    detail.not_stated.append(ref.name)
            detail.notes = self._comparability_notes(refs, [pid])
        else:
            for s in self.specs_by_pid.get(pid, []):
                if s.parse_failed or "SUMMARY_TABLE_CONFLICT" in s.warnings:
                    continue
                a = self.attr_rows.get(s.attribute_key, {})
                detail.specifications.append(Value(
                    attribute=s.attribute_key, display_name=a.get("display_name") or s.attribute_key,
                    mode=s.mode.value, value=self._spec_value(s), value_raw=s.value_raw,
                    unit=s.unit, qualifiers=dict(s.qualifiers), source=self._source_from_spec(s)))
            detail.notes.append("Attributes not listed are not stated in the datasheet.")
        detail.open_issues = [
            {k: i[k] for k in ("severity", "code", "attribute_key", "message") if i.get(k)}
            for i in self.issues_by_pid.get(pid, []) if i.get("severity") in ("error", "warning")]
        return detail

    def _check(self, cond: Condition, ref: AttrRef, v: Value | None) -> bool | None:
        """True/False if decidable; None if the value is not stated."""
        if cond.op == "exists":
            return v is not None
        if cond.op == "not_exists":
            return v is None
        if v is None:
            return None
        val, target = v.value, cond.value
        if isinstance(val, dict):                         # spec range: compare on max (or min)
            val = val.get("max") if cond.op in ("gt", "gte", "eq", "ne") else val.get("min")
        if cond.op in ("gt", "gte", "lt", "lte"):
            if not isinstance(val, int | float) or isinstance(val, bool):
                raise ValueError(f"{ref.name} is not numeric; cannot use {cond.op}")
            t = float(target)
            return {"gt": val > t, "gte": val >= t, "lt": val < t, "lte": val <= t}[cond.op]
        items = val if isinstance(val, list) else [x.strip() for x in str(val).split(";")]
        norm_items = [str(x).casefold() for x in items]
        if cond.op == "contains":
            needle = str(target).casefold()
            return any(needle in x for x in norm_items)
        if cond.op == "in":
            options = {str(x).casefold() for x in (target if isinstance(target, list) else [target])}
            return any(x in options for x in norm_items)
        if isinstance(val, bool) or isinstance(target, bool):
            eq = bool(val) == (str(target).casefold() in ("true", "yes", "1") if not isinstance(target, bool) else target)
        elif isinstance(val, int | float):
            eq = float(val) == float(target)
        else:
            eq = str(val).casefold() == str(target).casefold()
        return eq if cond.op == "eq" else not eq

    def filter_products(self, conditions: list[Condition | dict]) -> FilterResult:
        conds = [c if isinstance(c, Condition) else Condition.model_validate(c) for c in conditions]
        result = FilterResult(conditions=conds, match_count=0, matches=[])
        resolved: list[tuple[Condition, AttrRef]] = []
        for c in conds:
            ref = self.resolve_attribute(c.attribute, c.mode)   # aliases win: memory -> memory_gb
            group = ATTRIBUTE_GROUPS.get(c.attribute.strip().casefold())
            if ref is None and group:
                result.errors.append(f"{c.attribute!r} is a group; filter on one of: " + ", ".join(group))
                return result
            if ref is None:
                result.unknown_attributes.append(c.attribute)
            else:
                resolved.append((c, ref))
        if result.unknown_attributes:
            result.errors.append("unknown attribute(s): " + ", ".join(result.unknown_attributes)
                                 + "; use list_attributes to see valid names")
            return result
        for pid in sorted(self.rows):
            values, ok, missing = [], True, []
            for c, ref in resolved:
                v = self.value_of(pid, ref)
                try:
                    verdict = self._check(c, ref, v)
                except (ValueError, TypeError) as exc:
                    result.errors.append(str(exc))
                    return result
                if verdict is None:
                    missing.append(ref.name)
                elif not verdict:
                    ok = False
                if v is not None:
                    values.append(v)
            if ok and missing:
                for m in missing:
                    result.not_stated.append({"product_id": pid, "attribute": m})
            elif ok:
                result.matches.append(FilterMatch(product=self._ref(pid), values=values))
        result.match_count = len(result.matches)
        if result.not_stated:
            result.notes.append("Products listed under not_stated could not be evaluated because the "
                                "datasheet does not state the value; they are neither included nor excluded.")
        result.notes += self._comparability_notes([r for _, r in resolved],
                                                  [m.product.product_id for m in result.matches])
        return result

    DEFAULT_COMPARE = ["category", "manufacturer", "module_family", "gpu_architecture", "cuda_cores",
                       "tensor_cores", "cpu_cores", "memory_gb", "memory_type", "memory_bw_gbps",
                       "ai_tops", "ai_tops_super", "ai_tops_basis", "fp4_tflops", "fp32_tflops",
                       "power_min_w", "power_max_w", "power_super_max_w", "op_temp_min_c",
                       "op_temp_max_c", "module_tj_max_c", "ethernet_ports", "poe_ports",
                       "lifecycle_status"]

    def compare_products(self, products: list[str], attributes: list[str] | None = None) -> CompareResult:
        refs_p, unresolved = [], []
        for name in products:
            r = self.find_products(name)
            if r.status == "matched" and r.product.product_id not in [p.product_id for p in refs_p]:  # type: ignore[union-attr]
                refs_p.append(r.product)
            elif r.status != "matched":
                unresolved.append(r)
        pids = [p.product_id for p in refs_p]
        result = CompareResult(products=refs_p, rows=[], unresolved=unresolved)
        if len(pids) < 2:
            result.notes.append("At least two resolvable products are needed for a comparison.")
        names = expand_groups(attributes) if attributes else [c for c in self.DEFAULT_COMPARE
                               if any(self.rows[p].get(c) is not None for p in pids)]
        requested: list[AttrRef] = []
        for a in names:
            ref = self.resolve_attribute(a)
            if ref is None:
                result.unknown_attributes.append(a)
            else:
                requested.append(ref)
        refs = []
        for ref in self._with_super(requested):
            values = {p: self.value_of(p, ref) for p in pids}
            if ref not in requested and all(v is None for v in values.values()):
                continue                         # auto-added Super row with no data: omit
            refs.append(ref)
            disp, unit, fam, _ = self._display(ref)
            result.rows.append(CompareRow(attribute=ref.name, display_name=disp, unit=unit,
                                          metric_family=fam, values=values))
        result.notes += self._comparability_notes(refs, pids)
        if any(v is None for row in result.rows for v in row.values.values()):
            result.notes.append("null = not stated in that product's datasheet (not zero, not 'no').")
        return result

    def list_attributes(self, query: str | None = None) -> list[AttributeInfo]:
        out = []
        seen_keys = set()
        for col in self.columns:
            ref = self._index[_norm(col)]
            disp, unit, fam, vtype = self._display(ref)
            coverage = sum(1 for r in self.rows.values() if r.get(col) is not None)
            doc = self.catalog.column_docs.get(col)
            out.append(AttributeInfo(attribute=col, display_name=disp, kind="column", unit=unit,
                                     value_type=vtype, metric_family=fam, coverage=coverage,
                                     description=doc))
            if ref.key:
                seen_keys.add(ref.key)
        for key, a in self.attr_rows.items():
            if key in seen_keys or a.get("products_column"):
                continue
            out.append(AttributeInfo(attribute=key, display_name=a.get("display_name") or key,
                                     kind="specification", unit=a.get("canonical_unit"),
                                     value_type=a.get("value_type"), metric_family=a.get("metric_family"),
                                     coverage=int(a.get("coverage") or 0), description=a.get("description")))
        if query:
            q = _norm(query)
            out = [a for a in out if q in _norm(f"{a.attribute} {a.display_name} {a.description or ''}")]
        return out
