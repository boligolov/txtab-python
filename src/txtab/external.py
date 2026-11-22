"""Opening external data: reference= files and storage=columns directories (tables.md, archive.md)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Optional, Protocol

from .errors import FAIL, Diagnostic, diag
from .model import Table, TableData
from .parse import data_checks, resolve_addresses
from .text import Unterminated, decoder_for, delim_chars, quote_char, same_encoding, sniff_bom, split_record


class Source(Protocol):
    """Where external data comes from: a folder, an archive."""

    def read(self, path: str) -> Optional[bytes]:
        """Bytes of a file by path relative to the main file's directory, or None."""

    def list(self, directory: str) -> Optional[list[str]]:
        """Names directly inside a directory (directories end with '/'), or None if it does not exist."""


class Gap(Exception):
    """A spec-allowed feature this implementation lacks (e.g. a compression method)."""


class DirectorySource:
    """External data next to a .txtab on the file system."""

    def __init__(self, base: str):
        self.base = base

    def read(self, path: str) -> Optional[bytes]:
        p = os.path.join(self.base, path)
        if os.path.isfile(p):
            with open(p, "rb") as f:
                return f.read()
        return None

    def list(self, directory: str) -> Optional[list[str]]:
        p = os.path.join(self.base, directory)
        if not os.path.isdir(p):
            return None
        return [e.name + "/" if e.is_dir() else e.name for e in os.scandir(p)]


@dataclass
class OpenResult:
    diagnostics: list[Diagnostic] = field(default_factory=list)
    gap: Optional[str] = None

    @property
    def error(self) -> Optional[Diagnostic]:
        return next((d for d in self.diagnostics if d.severity == FAIL), None)

    @property
    def ok(self) -> bool:
        return self.error is None and self.gap is None


def _lines(text: str) -> list[str]:
    parts = [p[:-1] if p.endswith("\r") else p for p in text.split("\n")]
    if parts and parts[-1] == "":
        parts.pop()
    return parts


def _decode(t: Table, data: bytes, out: list[Diagnostic], what: str) -> Optional[str]:
    bom = sniff_bom(data)
    enc = t.encoding
    if bom:
        if "encoding" in t.keys and not same_encoding(t.keys["encoding"], bom[0]):
            out.append(diag("encoding-mismatch", f"{what}: encoding={t.keys['encoding']} but the BOM says {bom[0]}",
                            t.line, t.index))
        enc = bom[0]
        data = data[bom[1]:]
    try:
        return (decoder_for(enc) or decoder_for("UTF-8"))(data)
    except UnicodeDecodeError:
        out.append(diag("encoding-invalid-bytes", f"{what} does not decode as {enc}", t.line, t.index))
        return None


def open_table(t: Table, src: Source) -> OpenResult:
    """Opens a table's external data into t.data; inline tables are already open."""
    res = OpenResult()
    if t.reference is None:
        return res
    try:
        if t.storage == "columns":
            _open_columns(t, src, res.diagnostics)
        else:
            _open_rows(t, src, res.diagnostics)
    except Gap as e:
        res.gap = str(e)
    return res


def _open_rows(t: Table, src: Source, out: list[Diagnostic]) -> None:
    data = src.read(t.reference)
    if data is None:
        out.append(diag("reference-not-found", f"{t.reference} is missing; the table is metadata-only", t.line,
                        t.index))
        return
    text = _decode(t, data, out, t.reference)
    if text is None:
        return
    delim, quote = delim_chars(t.delim), quote_char(t.quote)
    rows: list[list[str]] = []
    for k, line in enumerate(_lines(text)):
        r = split_record(line, delim, quote)
        if isinstance(r, Unterminated):
            out.append(diag("quoted-value-raw-newline", f"{t.reference} line {k + 1}: a quoted value runs past the "
                                                        f"end of the line", t.line, t.index))
            return
        rows.append(r)
    header = (rows.pop(0) if rows else []) if t.header == 1 else None
    t.data = TableData(header, rows)
    t.rows_read = len(rows)
    t.width = len(header) if header is not None else (len(rows[0]) if rows else None)
    for k, r in enumerate(rows):
        if t.width is not None and len(r) != t.width:
            out.append(diag("record-arity-mismatch", f"{t.reference} record {k}: {len(r)} fields, expected {t.width}",
                            t.line, t.index))
            return
    if len(rows) != t.rows:
        out.append(diag("rows-mismatch", f"rows={t.rows} but {t.reference} has {len(rows)} records", t.line, t.index))
    if t.columns_declared is not None and t.width is not None and t.width != t.columns_declared:
        out.append(diag("columns-mismatch", f"columns={t.columns_declared} but {t.reference} has {t.width}", t.line,
                        t.index))
    for c in t.columns:
        if not c.physical:
            continue
        if t.header == 1 and header is not None:
            want = c.title if c.title is not None else c.name
            c.cell = header.index(want) if want in header else None
        else:
            c.cell = c.index
    out.extend(resolve_addresses(t))
    out.extend(data_checks(t))


_COL = re.compile(r"(\d+)(?:-([A-Za-z_][A-Za-z0-9_]*))?(\.col|/)\Z")


def _open_columns(t: Table, src: Source, out: list[Diagnostic]) -> None:
    d = t.reference
    listing = src.list(d)
    if listing is None:
        out.append(diag("reference-not-found", f"{d} is missing; the table is metadata-only", t.line, t.index))
        return
    sectioned = t.section_size is not None
    files = []
    for n in listing:
        m = _COL.match(n)
        if m and (m.group(3) == "/") == sectioned:
            files.append((n, int(m.group(1)), m.group(2)))
    physical = [c for c in t.columns if c.physical]
    for k, c in enumerate(physical):
        want = c.index if c.index is not None else k
        f = next((x for x in files if (x[2] == c.name if c.name is not None else x[1] == want)), None)
        if f is None:
            out.append(diag("col-file-missing", f"{d}: no .col file for column {c.name or want}", c.line, t.index))
            return
        c.cell = f[1]
    if t.columns_declared is not None and len(files) != t.columns_declared:
        out.append(diag("col-count-mismatch", f"{d} has {len(files)} columns, columns={t.columns_declared}", t.line,
                        t.index))
        return
    files.sort(key=lambda x: x[1])

    def decode_col(path: str) -> Optional[list[str]]:
        b = src.read(path)
        if b is None:
            return None
        text = _decode(t, b, out, path)
        return None if text is None else _lines(text)

    columns: list[list[str]] = []
    if not sectioned:
        for entry, _, _ in files:
            vals = decode_col(d + entry)
            if vals is None:
                return
            if len(vals) != t.rows:
                out.append(diag("col-line-count-mismatch", f"{d}{entry} has {len(vals)} lines, rows={t.rows}", t.line,
                                t.index))
                return
            columns.append(vals)
    else:
        size = t.section_size
        starts = [sorted(n for n in (src.list(d + f[0]) or []) if re.match(r"\d+\.col\Z", n)) for f in files]
        keys = [[int(n[:-4]) for n in s] for s in starts]
        if any(k != keys[0] for k in keys):
            out.append(diag("section-boundary-mismatch", f"{d}: columns have different section boundaries", t.line,
                            t.index))
            return
        for (entry, _, _), secs in zip(files, starts):
            vals: list[str] = []
            for j, sec in enumerate(secs):
                part = decode_col(d + entry + sec)
                if part is None:
                    return
                start = int(sec[:-4])
                if start != j * size or len(part) != min(size, t.rows - j * size):
                    out.append(diag("section-partition-error", f"{d}{entry}{sec}: sections do not partition the rows "
                                                               f"by {size}", t.line, t.index))
                    return
                vals.extend(part)
            if len(vals) != t.rows:
                out.append(diag("section-partition-error", f"{d}{entry}: sections hold {len(vals)} rows, "
                                                           f"rows={t.rows}", t.line, t.index))
                return
            columns.append(vals)
    t.data = TableData(None, [list(r) for r in zip(*columns)] if columns else [[] for _ in range(t.rows)])
    t.rows_read = t.rows
    t.width = len(columns)
    out.extend(resolve_addresses(t))
    out.extend(data_checks(t))
