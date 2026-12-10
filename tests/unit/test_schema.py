import pytest
from pydantic import ValidationError

from rapidflare_fde.catalog.schema import (
    VALUE_PARSE_FAILED,
    AttributeDefinition,
    Category,
    ExtractionIssue,
    Mode,
    Product,
    ProductSpecification,
    Provenance,
    Severity,
    SourceDocument,
    SourceRegion,
    SourceStatus,
    ValueType,
)


def table_prov(page=1, row=1):
    return Provenance(
        source_file="X_datasheet.pdf",
        page=page,
        region=SourceRegion.TABLE,
        table_row=row,
        method="pdfplumber.table",
    )


def spec(**kw):
    base = dict(
        product_id="p",
        attribute_key="gpu_cuda_cores",
        spec_group="Compute",
        attribute_raw="GPU CUDA Cores",
        value_raw="1,792",
        value_type=ValueType.INTEGER,
        value_num=1792,
        provenance=table_prov(),
    )
    base.update(kw)
    return ProductSpecification(**base)


# --- Provenance -------------------------------------------------------------

def test_provenance_requires_page_ge_1():
    with pytest.raises(ValidationError):
        Provenance(source_file="a.pdf", page=0, region=SourceRegion.SUMMARY, method="regex:S01")


def test_table_provenance_requires_row():
    with pytest.raises(ValidationError):
        Provenance(source_file="a.pdf", page=1, region=SourceRegion.TABLE, method="m")


def test_non_table_provenance_rejects_row():
    with pytest.raises(ValidationError):
        Provenance(source_file="a.pdf", page=1, region=SourceRegion.SUMMARY, table_row=3, method="m")


def test_provenance_cite():
    assert table_prov(page=2, row=7).cite() == "X_datasheet.pdf p.2 (table row 7)"
    p = Provenance(source_file="a.pdf", page=1, region=SourceRegion.SUMMARY, method="regex:S01")
    assert p.cite() == "a.pdf p.1 (summary)"


# --- ProductSpecification -----------------------------------------------------

def test_integer_stays_int():
    s = spec()
    assert s.value_num == 1792 and isinstance(s.value_num, int)


def test_number_keeps_float():
    s = spec(value_type=ValueType.NUMBER, value_raw="204.8", value_num=204.8, unit="GB/s")
    assert s.value_num == 204.8


def test_integer_type_rejects_float():
    with pytest.raises(ValidationError):
        spec(value_num=1792.5)


def test_explicit_zero_is_valid_value():
    s = spec(attribute_key="gpu_tensor_cores", value_raw="0", value_num=0)
    assert s.value_num == 0


def test_typed_slot_required_unless_parse_failed():
    with pytest.raises(ValidationError):
        spec(value_num=None)
    s = spec(value_num=None, warnings=[VALUE_PARSE_FAILED])
    assert s.parse_failed and s.value_raw == "1,792"


def test_range_requires_both_bounds_and_order():
    ok = spec(value_type=ValueType.RANGE, value_raw="15–40 W", value_num=None,
              value_min=15, value_max=40, unit="W")
    assert (ok.value_min, ok.value_max) == (15, 40)
    with pytest.raises(ValidationError):
        spec(value_type=ValueType.RANGE, value_raw="40–15 W", value_num=None,
             value_min=40, value_max=15)
    with pytest.raises(ValidationError):
        spec(value_type=ValueType.RANGE, value_raw="15 W", value_num=None, value_min=15)


@pytest.mark.parametrize(
    "vtype,slot",
    [
        (ValueType.BOOLEAN, {"value_bool": True}),
        (ValueType.ENUM, {"value_text": "LPDDR5"}),
        (ValueType.TEXT, {"value_text": "MIL-STD-810G"}),
        (ValueType.LIST, {"value_list": ["CE", "FCC"]}),
        (ValueType.DIMENSIONS, {"value_parts": [1.0, 2.0, 3.0]}),
        (ValueType.FORM_FACTOR, {"value_parts": [100.0, 87.0]}),
    ],
)
def test_each_value_type_slot(vtype, slot):
    s = spec(value_type=vtype, value_num=None, **slot)
    assert s.value_type is vtype


def test_empty_list_is_not_a_value():
    with pytest.raises(ValidationError):
        spec(value_type=ValueType.LIST, value_num=None, value_list=[])


def test_raw_value_required():
    with pytest.raises(ValidationError):
        spec(value_raw="")


def test_extra_fields_forbidden():
    with pytest.raises(ValidationError):
        spec(confidence=0.9)


def test_key_includes_mode_and_region():
    s = spec(mode=Mode.SUPER)
    assert s.key == ("p", "gpu_cuda_cores", Mode.SUPER, SourceRegion.TABLE)


# --- Other models -------------------------------------------------------------

def test_attribute_definition_key_pattern():
    AttributeDefinition(key="ok_key", display_name="d", spec_group="g",
                        value_type=ValueType.TEXT, description="x")
    with pytest.raises(ValidationError):
        AttributeDefinition(key="Bad Key", display_name="d", spec_group="g",
                            value_type=ValueType.TEXT, description="x")


def test_product_columns_keep_int_and_none():
    prov = table_prov()
    p = Product(
        product_id="p",
        columns={"cuda_cores": 128, "fp32_tflops": 0.236, "tensor_cores": 0, "ai_tops": None},
        column_provenance={"cuda_cores": prov, "fp32_tflops": prov, "tensor_cores": prov},
    )
    assert isinstance(p.columns["cuda_cores"], int)
    assert p.columns["tensor_cores"] == 0 and p.columns["ai_tops"] is None
    assert p.comment("cuda_cores") == "X_datasheet.pdf p.1 (table row 1)" and p.comment("ai_tops") is None


def test_product_every_value_needs_a_source():
    with pytest.raises(ValidationError):
        Product(product_id="p", columns={"memory_gb": 8})
    with pytest.raises(ValidationError):
        Product(product_id="p", columns={"memory_gb": None}, column_notes={"memory_gb": "x"})
    p = Product(product_id="p", columns={"category": "Edge AI System"},
                column_notes={"category": "Derived by rule"})
    assert p.comment("category") == "Derived by rule"


def test_source_failed_requires_error():
    with pytest.raises(ValidationError):
        SourceDocument(source_file="a.pdf", sha256="0" * 64, size_bytes=1, status=SourceStatus.FAILED)
    SourceDocument(source_file="a.pdf", sha256="0" * 64, size_bytes=1,
                   status=SourceStatus.FAILED, error="corrupt")


def test_issue_code_pattern():
    ExtractionIssue(issue_id="a:X:1", severity=Severity.INFO, code="MANUFACTURER_DERIVED", message="m")
    with pytest.raises(ValidationError):
        ExtractionIssue(issue_id="a", severity=Severity.INFO, code="lowercase", message="m")
