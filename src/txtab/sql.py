"""Selecting SQL statements for a target dialect (sql.md#matching-a-target-dialect)."""

from __future__ import annotations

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


def apply_sql(doc: Doc, target: str, strict: bool = False,
              section: Optional[str] = None) -> tuple[list[SqlLine], list[Diagnostic]]:
    """Statements in execution order (pre-data in file order, then post-data) and the warnings."""
    out: list[SqlLine] = []
    warnings: list[Diagnostic] = []
    for sec in ("pre-data", "post-data"):
        if section and section != sec:
            continue
        for line in doc.sql:
            if line.section != sec:
                continue
            k = match_kind(line, target)
            if k == "none":
                continue
            table = line.table if line.table >= 0 else None
            if k == "family":
                warnings.append(diag("sql-dialect-family", f"{line.token} for target {target}", line.line, table))
            if k == "version-mismatch":
                warnings.append(diag("sql-version-mismatch", f"{line.token} for target {target}", line.line, table))
                if strict:
                    continue
            out.append(line)
    if not out:
        warnings.append(diag("sql-no-match", f"no SQL line matches {target}"))
    return out, warnings
