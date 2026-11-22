"""Text Tables (.txtab): plain text tables that describe themselves.

>>> import txtab
>>> doc = txtab.load("orders.txtab")
>>> doc.ok, [t.name for t in doc.tables]
"""

from __future__ import annotations

import os
from typing import Optional, Union

from .archive import ArchiveResult, CommentInfo, parse_archive
from .describe import describe_csv
from .errors import CODES, FAIL, WARN, Diagnostic, ParseFail
from .external import DirectorySource, OpenResult, Source, open_table
from .formula import FormulaError, parse_formula
from .model import Chart, Column, Doc, Link, Note, SqlLine, Table, TableData
from .parse import parse, verify_ok
from .sql import Applied, Statement, apply_sql, check_sql_references, match_kind, read_script

__version__ = "0.1.0"
SPEC_VERSION = "0.1"

__all__ = [
    "Applied", "ArchiveResult", "CODES", "Statement", "check_sql_references", "read_script", "Chart", "Column", "CommentInfo", "Diagnostic", "DirectorySource", "Doc", "FAIL",
    "FormulaError", "Link", "Loaded", "Note", "OpenResult", "ParseFail", "Source", "SqlLine", "Table", "TableData",
    "WARN", "apply_sql", "describe_csv", "load", "match_kind", "open_table", "parse", "parse_archive",
    "parse_formula", "verify_ok",
]


class Loaded:
    """A file read from disk with its external data opened: what `txtab verify` checks."""

    def __init__(self, path: str, doc: Doc, archive: Optional[ArchiveResult], opened: dict[int, OpenResult],
                 source: Optional[Source] = None, sql_diagnostics: Optional[list[Diagnostic]] = None):
        self.path = path
        self.doc = doc
        self.archive = archive
        self.opened = opened
        self.source = source
        """Where reference= files are read from: the folder of the file, or the archive."""
        self.sql_diagnostics = sql_diagnostics or []
        """sql-reference-not-found for reference= scripts that are missing."""

    @property
    def diagnostics(self) -> list[Diagnostic]:
        out = list(self.doc.diagnostics)
        for r in self.opened.values():
            out.extend(d for d in r.diagnostics if d not in out)
        return out + self.sql_diagnostics

    @property
    def gap(self) -> Optional[str]:
        if self.archive and self.archive.gap:
            return self.archive.gap
        return next((r.gap for r in self.opened.values() if r.gap), None)

    @property
    def ok(self) -> bool:
        return self.doc.ok and not any(d.severity == FAIL for d in self.diagnostics) and self.gap is None

    @property
    def verified(self) -> bool:
        """`txtab verify`: no FAIL, and no warning that verify escalates."""
        return self.ok and verify_ok(self.doc, self.diagnostics)


def load(path: Union[str, os.PathLike], open_data: bool = True) -> Loaded:
    """Reads a .txtab or .txtab.zip from disk; with open_data, also opens every reference= and column directory."""
    path = os.fspath(path)
    with open(path, "rb") as f:
        data = f.read()
    outside = DirectorySource(os.path.dirname(os.path.abspath(path)))
    archive = None
    if path.lower().endswith(".zip"):
        archive = parse_archive(data, os.path.basename(path), outside)
        doc, source = archive.doc, archive.source
        opened = dict(archive.opened)
    else:
        doc, source, opened = parse(data), outside, {}
    sql_diagnostics = []
    if open_data and doc.ok and source is not None:
        for t in doc.tables:
            if t.reference is not None and t.index not in opened:
                opened[t.index] = open_table(t, source)
        sql_diagnostics = check_sql_references(doc, source)
    return Loaded(path, doc, archive, opened, source, sql_diagnostics)
