"""Issue codes and a lightweight draft type.

Modules that find problems return ``IssueDraft`` objects. The pipeline adds
context (product, file, page) and turns them into ``ExtractionIssue`` rows with
deterministic ids. Codes are documented in docs/extraction_strategy.md section 6.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from rapidflare_fde.catalog.schema import ExtractionIssue, Severity

# Normaliser-level codes
VALUE_PARSE_FAILED = "VALUE_PARSE_FAILED"
UNIT_MISMATCH = "UNIT_MISMATCH"
UNIT_ASSUMED = "UNIT_ASSUMED"
UNEXPECTED_ENUM_VALUE = "UNEXPECTED_ENUM_VALUE"
UNKNOWN_ATTRIBUTE = "UNKNOWN_ATTRIBUTE"

DEFAULT_SEVERITY: dict[str, Severity] = {
    VALUE_PARSE_FAILED: Severity.WARNING,
    UNIT_MISMATCH: Severity.WARNING,
    UNIT_ASSUMED: Severity.INFO,
    UNEXPECTED_ENUM_VALUE: Severity.WARNING,
    UNKNOWN_ATTRIBUTE: Severity.WARNING,
}


@dataclass(frozen=True)
class IssueDraft:
    code: str
    message: str
    severity: Severity | None = None
    attribute_key: str | None = None
    page: int | None = None
    details: dict[str, str] = field(default_factory=dict)
    suggested_action: str | None = None

    @property
    def effective_severity(self) -> Severity:
        return self.severity or DEFAULT_SEVERITY.get(self.code, Severity.WARNING)

    def to_issue(
        self, seq: int, *, product_id: str | None, source_file: str | None
    ) -> ExtractionIssue:
        return ExtractionIssue(
            issue_id=f"{source_file or '-'}:{self.code}:{seq}",
            severity=self.effective_severity,
            code=self.code,
            product_id=product_id,
            source_file=source_file,
            page=self.page,
            attribute_key=self.attribute_key,
            message=self.message,
            suggested_action=self.suggested_action,
            details=dict(self.details),
        )
