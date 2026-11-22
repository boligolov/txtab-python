"""Selecting SQL statements for a target dialect (sql.md#matching-a-target-dialect)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .errors import Diagnostic, diag
from .model import Doc, SqlLine
from .parse import split_dialect


def match_kind(line: SqlLine, target: str) -> str:
    """exact, family, version-mismatch or none."""
    dialect, version, _ = split_dialect(target)
    if line.dialect != dialect:
        return "none"
    if line.version == version:
        return "exact"
    if line.version is None or version is None:
        return "family"
    return "version-mismatch"


@dataclass
class Statement:
    line: SqlLine
    text: str
    """The inline statement, or the whole script read from the line's reference= file."""


@dataclass
class Applied:
    statements: list[Statement] = field(default_factory=list)
    """In execution order: pre-data in file order, then post-data."""
    warnings: list[Diagnostic] = field(default_factory=list)
    references: list[str] = field(default_factory=list)
    """The reference= files read, in order."""

    @property
    def lines(self) -> list[SqlLine]:
        return [s.line for s in self.statements]


def read_script(line: SqlLine, source) -> Optional[str]:
    """A reference= script: UTF-8, BOM stripped; None when it is missing."""
    if not line.reference or source is None:
        return None
    data = source.read(line.reference)
    if data is None:
        return None
    return data.decode("utf-8", "replace").lstrip("\ufeff")


def check_sql_references(doc: Doc, source) -> list[Diagnostic]:
    """sql-reference-not-found for every reference= script that cannot be read."""
    return [diag("sql-reference-not-found", f"{x.reference} is missing; the line is skipped", x.line,
                 x.table if x.table >= 0 else None)
            for x in doc.sql if x.reference is not None and read_script(x, source) is None]


def apply_sql(doc: Doc, target: str, strict: bool = False, section: Optional[str] = None, source=None) -> Applied:
    """The statements for a target dialect, a referenced script in place of its line, and the warnings."""
    out = Applied()
    matched = False
    for sec in ("pre-data", "post-data"):
        if section and section != sec:
            continue
        for line in doc.sql:
            if line.section != sec:
                continue
            k = match_kind(line, target)
            if k == "none":
                continue
            matched = True
            table = line.table if line.table >= 0 else None
            if k == "family":
                out.warnings.append(diag("sql-dialect-family", f"{line.token} for target {target}", line.line, table))
            if k == "version-mismatch":
                out.warnings.append(diag("sql-version-mismatch", f"{line.token} for target {target}", line.line, table))
                if strict:
                    continue
            if line.reference is not None:
                text = read_script(line, source)
                if text is None:
                    out.warnings.append(diag("sql-reference-not-found", f"{line.reference} is missing; the line is "
                                                                        f"skipped", line.line, table))
                    continue
                out.references.append(line.reference)
                out.statements.append(Statement(line, text))
            else:
                out.statements.append(Statement(line, line.statement))
    if not matched:
        out.warnings.append(diag("sql-no-match", f"no SQL line matches {target}"))
    return out
