"""The error-code registry of spec/errors.md: severity and behaviour under ``txtab verify``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

FAIL = "FAIL"
WARN = "WARN"

# verify: "-" unchanged, "fail" escalated to FAIL, "never" stays a warning
CODES: dict[str, tuple[str, str]] = {}


def _reg(severity: str, verify: str, *codes: str) -> None:
    for c in codes:
        CODES[c] = (severity, verify)


# file and first line
_reg(FAIL, "-", "prefix-invalid", "kv-malformed", "value-invalid", "first-line-not-ascii",
     "encoding-mixed-inline", "encoding-invalid-bytes")
_reg(WARN, "-", "key-unknown", "key-duplicate", "key-misplaced", "version-unknown", "encoding-unknown",
     "encoding-mismatch")
# system lines
_reg(FAIL, "-", "keyword-malformed", "column-in-file-block", "agg-in-file-block", "link-in-file-block",
     "chart-in-file-block", "note-address-in-file-block", "directive-after-data")
_reg(WARN, "-", "keyword-unknown", "meta-duplicate")
# tables
_reg(FAIL, "-", "tables-mismatch", "tables-missing", "table-missing-rows", "table-name-invalid",
     "table-name-duplicate", "data-in-reference-table", "reference-escapes-dir", "storage-columns-without-dir")
_reg(WARN, "fail", "rows-mismatch", "columns-mismatch")
_reg(WARN, "never", "reference-not-found")
_reg(WARN, "-", "section-size-without-columns")
# data records
_reg(FAIL, "-", "record-arity-mismatch", "quote-none-delimiter-in-value", "quoted-value-raw-newline")
_reg(WARN, "-", "record-starts-with-prefix")
# columns
_reg(FAIL, "-", "column-missing-name", "column-name-invalid", "column-missing-index",
     "column-malformed-attribute", "unit-unknown-column")
_reg(WARN, "-", "column-unknown-attribute", "column-name-header-mismatch", "column-title-header-mismatch",
     "column-duplicate", "references-unresolved")
_reg(WARN, "never", "column-count-mismatch", "default-with-nulls")
# computed columns
_reg(FAIL, "-", "formula-references-computed", "formula-unknown-reference", "formula-parse-error",
     "formula-index-forbidden", "formula-requires-header", "computed-materialized-mismatch")
_reg(WARN, "-", "computed-default-ignored")
_reg(WARN, "never", "computed-stale")
# aggregates
_reg(WARN, "-", "agg-unknown", "agg-duplicate", "agg-type-mismatch")
_reg(WARN, "never", "agg-arity-mismatch", "agg-mismatch")
# sql
_reg(FAIL, "-", "sql-dialect-missing")
_reg(WARN, "-", "sql-unknown-dialect", "sql-dialect-family", "sql-version-mismatch", "sql-no-match")
_reg(WARN, "never", "ddl-column-mismatch", "sql-reference-not-found")
# notes and links
_reg(FAIL, "-", "note-malformed", "note-missing-text", "note-row-and-key", "link-malformed", "link-missing-href",
     "link-missing-address", "link-row-and-key")
_reg(WARN, "never", "note-unresolved", "link-unresolved", "link-unsafe-scheme")
_reg(WARN, "-", "link-duplicate", "link-unknown-column", "link-template-malformed")
# charts
_reg(FAIL, "-", "chart-missing-type", "chart-missing-name", "chart-unknown-column",
     "chart-missing-required-channel", "chart-vega-invalid-json")
_reg(WARN, "-", "chart-duplicate-name", "chart-unknown-type", "chart-unknown-channel")
# archive and column storage
_reg(FAIL, "-", "zip-main-not-first", "zip-main-bad-name", "zip-unsupported-compression", "zip-encrypted",
     "col-file-missing", "col-count-mismatch", "col-line-count-mismatch", "section-partition-error",
     "section-boundary-mismatch")
_reg(WARN, "-", "zip-comment-not-utf8", "zip-comment-not-prefix", "zip-comment-disagree")


@dataclass
class Diagnostic:
    code: str
    severity: str
    message: str
    line: Optional[int] = None
    """1-based line in the file (or the archive's main file)."""
    table: Optional[int] = None
    """Zero-based table index."""

    def __str__(self) -> str:
        where = f"line {self.line}: " if self.line else ""
        return f"{where}{self.severity} {self.code}: {self.message}"


def diag(code: str, message: str, line: Optional[int] = None, table: Optional[int] = None) -> Diagnostic:
    if code not in CODES:
        raise KeyError(f"unregistered code {code}")
    return Diagnostic(code, CODES[code][0], message, line, table)


class ParseFail(Exception):
    """Raised at the first FAIL-level problem; the parser stops there."""

    def __init__(self, d: Diagnostic):
        super().__init__(f"{d.code}: {d.message}")
        self.diagnostic = d


def escalated(code: str) -> bool:
    return CODES.get(code, ("", ""))[1] == "fail"
