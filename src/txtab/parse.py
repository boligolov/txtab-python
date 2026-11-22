"""Text Tables parser: bytes in, Doc out. Follows spec/ section by section; the first FAIL stops it."""

from __future__ import annotations

import json
import re
from typing import Callable, Optional, Union

from .errors import WARN, Diagnostic, ParseFail, diag
from .formula import FormulaError, parse_formula
from .model import Chart, Column, Doc, Link, Note, SqlLine, SystemLine, Table, TableData
from .text import (Decode, Unterminated, decoder_for, delim_chars, is_ascii_compatible, quote_char, same_encoding,
                   sniff_bom, split_record, tokenize_kv)

SUPPORTED_VERSIONS = ("0.1",)
KEYWORD = re.compile(r"[a-z][a-z0-9-]*\Z")
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
UINT = re.compile(r"\d+\Z")

FILE_KEYS = {"texttables", "tables"}
DEFAULT_KEYS = {"delim", "quote", "null", "encoding"}
TABLE_KEYS = {"name", "rows", "header", "columns", "reference", "storage", "section-size", "data-size"}
COLUMN_ATTRS = {
    "name", "title", "description", "index", "type", "format", "example", "unit", "required", "default", "min", "max",
    "len-min", "len-max", "enum", "pattern", "regexp-dialect", "unique", "references", "role", "agg", "order",
    "separator", "link", "formula", "materialized",
}
NUMERIC = {"int", "long", "float", "double", "decimal"}
AGGS = {"count-nonnull", "count-null", "count-distinct", "sum", "avg", "min", "max", "len-min", "len-max"}
NUMERIC_AGGS = {"sum", "avg", "min", "max"}
STRING_AGGS = {"len-min", "len-max"}

CHART_TYPES: dict[str, Callable[[set], bool]] = {
    "bar": lambda c: {"x", "y"} <= c,
    "line": lambda c: {"x", "y"} <= c,
    "area": lambda c: {"x", "y"} <= c,
    "point": lambda c: bool({"x", "y"} & c),
    "circle": lambda c: {"x", "y"} <= c,
    "arc": lambda c: "theta" in c,
    "rect": lambda c: {"x", "y", "color"} <= c,
    "tick": lambda c: bool({"x", "y"} & c),
    "boxplot": lambda c: bool({"x", "y"} & c),
    "text": lambda c: {"x", "y", "text"} <= c,
    "sparkline": lambda c: "y" in c,
}
CHANNELS = {"x", "y", "x2", "y2", "color", "size", "theta", "radius", "shape", "opacity", "column", "row", "detail",
            "order", "tooltip", "text"}
MODIFIERS = {"title", "aggregate", "bin", "stack", "sort", "limit", "hole"}

SQL_DIALECTS = {
    "ansi": "ansi", "mysql": "mysql", "mariadb": "mariadb", "postgres": "postgres", "postgresql": "postgres",
    "pg": "postgres", "mssql": "mssql", "sqlserver": "mssql", "sqlite": "sqlite", "oracle": "oracle", "db2": "db2",
    "clickhouse": "clickhouse", "snowflake": "snowflake", "bigquery": "bigquery", "duckdb": "duckdb",
}
SQL_TOKEN = re.compile(r"[a-z][a-z0-9_]*(?:-[0-9a-z][0-9a-z.]*)?\Z")


def split_dialect(token: str) -> tuple[str, Optional[str], bool]:
    """sql.md#dialects: (dialect, version, known) by the longest well-known prefix."""
    for n in sorted(SQL_DIALECTS, key=len, reverse=True):
        if token == n:
            return SQL_DIALECTS[n], None, True
        if token.startswith(n + "-"):
            return SQL_DIALECTS[n], token[len(n) + 1:], True
    return token, None, False


# ---------------------------------------------------------------- helpers


def reference_escapes(ref: str) -> bool:
    """reference= must be relative and stay inside its directory."""
    if re.match(r"([/\\]|[A-Za-z]:)", ref) or "://" in ref:
        return True
    depth = 0
    for seg in re.split(r"[/\\]", ref):
        if seg == "..":
            depth -= 1
        elif seg and seg != ".":
            depth += 1
        if depth < 0:
            return True
    return False


SAFE_SCHEMES = {"http", "https", "mailto"}


def safe_url(url: str) -> bool:
    m = re.match(r"([A-Za-z][A-Za-z0-9+.-]*):", url)
    return bool(m) and m.group(1).lower() in SAFE_SCHEMES


def _percent(v: str) -> str:
    out = []
    for b in v.encode("utf-8"):
        c = chr(b)
        out.append(c if re.match(r"[A-Za-z0-9\-._~]", c) else "%%%02X" % b)
    return "".join(out)


Piece = tuple[str, str]  # ("lit", text) or ("ph", name)


def parse_template(tpl: str) -> Optional[list[Piece]]:
    """A link= template as pieces; None when a `{` is never closed."""
    out: list[Piece] = []
    lit = []
    i = 0
    while i < len(tpl):
        c = tpl[i]
        if c == "{":
            if tpl[i + 1:i + 2] == "{":
                lit.append("{")
                i += 2
                continue
            end = tpl.find("}", i + 1)
            if end < 0:
                return None
            if lit:
                out.append(("lit", "".join(lit)))
                lit = []
            out.append(("ph", tpl[i + 1:end]))
            i = end + 1
            continue
        lit.append(c)
        i += 1
    if lit:
        out.append(("lit", "".join(lit)))
    return out


def stored_cell(t: Table, name: str) -> Optional[int]:
    """Position of a stored or materialized column by name: a bound column line, else a header cell."""
    for c in t.columns:
        if c.name == name and c.physical and c.cell is not None:
            return c.cell
    header = t.data.header if t.data and t.data.header else []
    return header.index(name) if name in header else None


def _placeholder_cell(t: Table, ph: str, cell: int) -> Optional[int]:
    if ph == "$":
        return cell
    if UINT.match(ph):
        return int(ph) if t.header == 0 else None
    return stored_cell(t, ph)


def expand_template(t: Table, pieces: list[Piece], record: list[str], cell: int) -> Optional[str]:
    """The final URL for one record, or None when a placeholder is null or unknown."""
    single = len(pieces) == 1 and pieces[0][0] == "ph"
    out = []
    for kind, v in pieces:
        if kind == "lit":
            out.append(v)
            continue
        pos = _placeholder_cell(t, v, cell)
        if pos is None or pos >= len(record) or t.is_null(record[pos]):
            return None
        out.append(record[pos] if single else _percent(record[pos]))
    return "".join(out)


def id_cell(t: Table) -> Optional[int]:
    """The id column: the single role=id column, else the single unique=1 column."""
    for pick in (lambda c: c.attrs.get("role") == "id", lambda c: c.attrs.get("unique") == "1"):
        found = [c for c in t.columns if pick(c)]
        if len(found) == 1:
            return found[0].cell
        if len(found) > 1:
            return None
    return None


def _resolve_col(t: Table, col: str) -> Optional[int]:
    if t.header == 0:
        if not UINT.match(col):
            return None
        n = int(col)
        return n if t.width is not None and n < t.width else None
    return stored_cell(t, col)


def _resolve_row(t: Table, row: Optional[str], key: Optional[str]) -> Optional[int]:
    recs = t.data.records if t.data else []
    if row is not None:
        if not UINT.match(row):
            return None
        n = int(row)
        return n if n < len(recs) else None
    if key is not None:
        idc = id_cell(t)
        if idc is None:
            return None
        for i, r in enumerate(recs):
            if idc < len(r) and not t.is_null(r[idc]) and r[idc] == key:
                return i
    return None


def resolve_addresses(t: Table) -> list[Diagnostic]:
    """Resolves note and link addresses against the table's data; returns the warnings."""
    out: list[Diagnostic] = []
    for n in t.notes:
        wants_row = n.row is not None or n.key is not None
        r = _resolve_row(t, n.row, n.key) if wants_row else None
        c = _resolve_col(t, n.col) if n.col is not None else None
        n.resolved_row, n.resolved_col = r, c
        n.resolved = (not wants_row or r is not None) and (n.col is None or c is not None)
        if not n.resolved:
            out.append(diag("note-unresolved", "note address does not resolve", n.line, t.index))
    seen: set[tuple[int, int]] = set()
    for lk in t.links:
        r = _resolve_row(t, lk.row, lk.key)
        c = _resolve_col(t, lk.col)
        lk.resolved_row, lk.resolved_col = r, c
        lk.resolved = r is not None and c is not None
        if not lk.resolved:
            out.append(diag("link-unresolved", "link address does not resolve", lk.line, t.index))
            continue
        if (r, c) in seen:
            out.append(diag("link-duplicate", "two links on one cell; the last wins", lk.line, t.index))
        seen.add((r, c))
    return out


def data_checks(t: Table) -> list[Diagnostic]:
    """Checks that need the data: defaults against nulls, link templates producing unsafe URLs."""
    out: list[Diagnostic] = []
    recs = t.data.records if t.data else []
    for c in t.columns:
        if c.cell is None:
            continue
        if "default" in c.attrs and not c.computed and any(c.cell < len(r) and t.is_null(r[c.cell]) for r in recs):
            out.append(diag("default-with-nulls", f"column {c.name or c.index} has default= and nulls in the data",
                            c.line, t.index))
        tpl = c.attrs.get("link")
        if tpl is not None:
            pieces = parse_template(tpl)
            if pieces and all(k == "lit" or _placeholder_cell(t, v, c.cell) is not None for k, v in pieces):
                for r in recs:
                    url = expand_template(t, pieces, r, c.cell)
                    if url is not None and not safe_url(url):
                        out.append(diag("link-unsafe-scheme",
                                        f"column {c.name or c.index}: a link's scheme is not http, https or mailto",
                                        c.line, t.index))
                        break
    for lk in t.links:
        if lk.resolved and not safe_url(lk.href):
            out.append(diag("link-unsafe-scheme", "link scheme is not http, https or mailto", lk.line, t.index))
    return out


def verify_ok(doc: Doc, extra: Optional[list[Diagnostic]] = None) -> bool:
    """verify: the parse succeeded and no warning escalates (errors.md, "→ FAIL")."""
    ds = doc.diagnostics + (extra or [])
    return doc.ok and not any(d.severity == WARN and d.code in ("rows-mismatch", "columns-mismatch") for d in ds)


# ---------------------------------------------------------------- lines


def _byte_lines(b: bytes) -> list[bytes]:
    parts = b.split(b"\n")
    if parts and parts[-1] == b"":
        parts.pop()
    return [p[:-1] if p.endswith(b"\r") else p for p in parts]


def _text_lines(s: str) -> list[str]:
    parts = s.split("\n")
    if parts and parts[-1] == "":
        parts.pop()
    return [p[:-1] if p.endswith("\r") else p for p in parts]


def parse(data: bytes) -> Doc:
    """Parses a .txtab file. Never raises for bad input: see doc.ok, doc.error, doc.diagnostics."""
    doc = Doc()
    try:
        _Parser(bytes(data), doc).run()
        doc.ok = True
    except ParseFail as e:
        doc.ok = False
        doc.error = e.diagnostic
        doc.diagnostics.append(e.diagnostic)
    return doc


def _fail(code: str, msg: str, line: Optional[int] = None, table: Optional[int] = None):
    raise ParseFail(diag(code, msg, line, table))


class _Parser:
    def __init__(self, data: bytes, doc: Doc):
        self.data = data
        self.doc = doc
        self.d = doc.diagnostics

    # -- lines

    def is_sys(self, i: int) -> bool:
        line = self.lines[i]
        p = self.p_line
        return line == p or line.startswith(p + (b" " if isinstance(line, bytes) else " "))

    def text(self, i: int, dec: Optional[Decode] = None) -> str:
        line = self.lines[i]
        if isinstance(line, str):
            return line
        try:
            return (dec or self.file_decode)(line)
        except UnicodeDecodeError:
            _fail("encoding-invalid-bytes", f"line {i + 1} does not decode", i + 1)

    def split_sys(self, s: str) -> tuple[str, str]:
        if s == self.P:
            return "--", ""
        rest = s[len(self.P) + 1:]
        k = rest.find(" ")
        return (rest, "") if k < 0 else (rest[:k], rest[k + 1:])

    def kv(self, payload: str, code: str, line: int, table: Optional[int], warn_dupes: bool = True) -> dict[str, str]:
        pairs, err = tokenize_kv(payload)
        if err:
            _fail(code, err, line, table)
        attrs: dict[str, str] = {}
        for k, v in pairs:
            if k in attrs and warn_dupes:
                self.d.append(diag("key-duplicate", f"{k}= repeated; the last wins", line, table))
            attrs[k] = v
        return attrs

    # -- the run

    def run(self) -> None:
        doc, d, data = self.doc, self.d, self.data
        bom = sniff_bom(data)
        doc.bom = bom[0] if bom else None
        lines: list[Union[bytes, str]]
        if bom and not is_ascii_compatible(bom[0]):
            try:
                text = decoder_for(bom[0])(data[bom[1]:])
            except UnicodeDecodeError:
                if not self._looks_recognized(bom):
                    return
                _fail("encoding-invalid-bytes", f"bytes do not decode as {bom[0]}")
            lines = _text_lines(text)
            first = lines[0] if lines else ""
        else:
            lines = _byte_lines(data[bom[1]:] if bom else data)
            first = lines[0].decode("latin-1") if lines else ""
        sp = first.find(" ")
        if sp < 0 or not first[sp + 1:].startswith("texttables="):
            return
        doc.recognized = True
        if any(ord(c) > 0x7F for c in first):
            _fail("first-line-not-ascii", "line 1 must be ASCII", 1)
        P = first[:sp]
        self.P = P
        doc.prefix = P
        if not 1 <= len(P) <= 8 or any(not 0x21 <= ord(c) <= 0x7E for c in P) or P[0].isascii() and P[0].isalnum():
            _fail("prefix-invalid", f'prefix "{P}" must be 1-8 printable ASCII characters, not starting with a letter '
                                    f"or digit", 1)

        fl = self.kv(first[sp + 1:], "kv-malformed", 1, None)
        doc.first_line = fl
        doc.version = fl.get("texttables")
        if fl.get("texttables") not in SUPPORTED_VERSIONS:
            d.append(diag("version-unknown", f"texttables={fl.get('texttables')} is not implemented; reading "
                                             f"best-effort", 1))
        for k in fl:
            if k in FILE_KEYS or k in DEFAULT_KEYS:
                continue
            if k in TABLE_KEYS:
                d.append(diag("key-misplaced", f"{k}= is a table key; ignored on the first line", 1))
            elif not k.startswith("x-"):
                d.append(diag("key-unknown", f"unknown key {k}=", 1))
        self.tables_declared = None
        if "tables" in fl:
            if not UINT.match(fl["tables"]):
                _fail("value-invalid", f"tables={fl['tables']}", 1)
            self.tables_declared = int(fl["tables"])
        self.check_dialect_values(fl, 1, None)
        self.fl = fl
        self.file_delim = fl.get("delim", "comma")
        self.file_quote = fl.get("quote", "none")
        self.check_prefix(self.file_delim, self.file_quote, 1, None)

        file_encoding = "UTF-8"
        if bom:
            file_encoding = bom[0]
            if "encoding" in fl and not same_encoding(fl["encoding"], bom[0]):
                d.append(diag("encoding-mismatch", f"encoding={fl['encoding']} but the BOM says {bom[0]}; the BOM "
                                                   f"wins", 1))
        elif "encoding" in fl:
            if not is_ascii_compatible(fl["encoding"]) or not decoder_for(fl["encoding"]):
                d.append(diag("encoding-unknown", f"unknown encoding {fl['encoding']}; using UTF-8", 1))
            else:
                file_encoding = fl["encoding"]
        doc.encoding = file_encoding
        self.file_encoding = file_encoding
        self.file_decode = decoder_for(file_encoding)
        self.lines = lines
        self.p_line = P.encode("ascii") if lines and isinstance(lines[0], bytes) else P
        doc.line_count = len(lines)
        doc.system_lines.append(SystemLine(1, first, "texttables", -1))

        cur: Optional[Table] = None
        self.names: set[str] = set()
        self.seen_meta: set[str] = set()
        i = 1
        n = len(lines)
        while i < n:
            if self.is_sys(i):
                text = self.text(i)
                kw, payload = self.split_sys(text)
                ln = i + 1
                if kw == "--":
                    doc.system_lines.append(SystemLine(ln, text, "--", cur.index if cur else -1))
                    i += 1
                    continue
                if not KEYWORD.match(kw):
                    _fail("keyword-malformed", f'"{kw}" is not a keyword', ln, cur.index if cur else None)
                if kw == "table":
                    if cur:
                        self.finish_table(cur)
                    cur = self.start_table(payload, ln, len(doc.tables))
                    doc.tables.append(cur)
                    self.seen_meta = set()
                    doc.system_lines.append(SystemLine(ln, text, kw, cur.index))
                    i += 1
                    continue
                doc.system_lines.append(SystemLine(ln, text, kw, cur.index if cur else -1))
                self.directive(kw, payload, ln, cur)
                i += 1
                continue
            if cur is None:
                _fail("directive-after-data", "data before the first table line", i + 1)
            if cur.reference is not None:
                _fail("data-in-reference-table", f"table {cur.label} has reference= and no inline data", i + 1,
                      cur.index)
            i = self.read_data(cur, i)
            self.finish_table(cur)
            cur = None
        if cur:
            self.finish_table(cur)

        if len(doc.tables) > 1 and self.tables_declared is None:
            _fail("tables-missing", f"{len(doc.tables)} table lines and no tables= on the first line", 1)
        expected = 1 if self.tables_declared is None else self.tables_declared
        if len(doc.tables) != expected:
            _fail("tables-mismatch", f"tables={expected} but {len(doc.tables)} table lines", 1)
        for t in doc.tables:
            for c in t.columns:
                ref = c.attrs.get("references")
                if ref is None:
                    continue
                tname, dot, col = ref.partition(".")
                target = next((x for x in doc.tables if x.name is not None and x.name == tname), None) if dot else None
                ok = target is not None and (any(x.name == col for x in target.columns)
                                             or col in (target.data.header or [] if target.data else []))
                if not ok:
                    d.append(diag("references-unresolved", f"references={ref} does not resolve", c.line, t.index))

    def _looks_recognized(self, bom: tuple[str, int]) -> bool:
        step = 4 if bom[0].startswith("UTF-32") else 2
        le = bom[0].endswith("LE")
        s = []
        i = bom[1]
        while i + step <= len(self.data) and len(s) < 64:
            b = self.data[i] if le else self.data[i + step - 1]
            if b == 0x0A:
                break
            s.append(chr(b))
            i += step
        s = "".join(s)
        sp = s.find(" ")
        return sp > 0 and s[sp + 1:].startswith("texttables=")

    # -- checks

    def check_dialect_values(self, kv: dict[str, str], line: int, table: Optional[int]) -> None:
        if kv.get("delim") == "":
            _fail("value-invalid", "delim= is empty", line, table)
        if kv.get("quote") == "":
            _fail("value-invalid", "quote= is empty", line, table)

    def check_prefix(self, delim: str, quote: str, line: int, table: Optional[int]) -> None:
        dc = delim_chars(delim)
        qc = quote_char(quote)
        if (dc and dc in self.P) or (qc and qc in self.P):
            _fail("prefix-invalid", f'prefix "{self.P}" contains the delimiter or the quote character', line, table)

    def start_table(self, payload: str, ln: int, index: int) -> Table:
        d = self.d
        kv = self.kv(payload, "kv-malformed", ln, index)
        for k in kv:
            if k in TABLE_KEYS or k in DEFAULT_KEYS:
                continue
            if k in FILE_KEYS:
                d.append(diag("key-misplaced", f"{k}= is a file key; ignored on a table line", ln, index))
            elif not k.startswith("x-"):
                d.append(diag("key-unknown", f"unknown key {k}=", ln, index))
        if "rows" not in kv:
            _fail("table-missing-rows", "table line without rows=", ln, index)
        if not UINT.match(kv["rows"]):
            _fail("value-invalid", f"rows={kv['rows']}", ln, index)
        if kv.get("header", "1") not in ("0", "1"):
            _fail("value-invalid", f"header={kv['header']}", ln, index)
        for k in ("columns", "data-size"):
            if k in kv and not UINT.match(kv[k]):
                _fail("value-invalid", f"{k}={kv[k]}", ln, index)
        if "section-size" in kv and not re.match(r"[1-9]\d*\Z", kv["section-size"]):
            _fail("value-invalid", f"section-size={kv['section-size']}", ln, index)
        storage = kv.get("storage", "rows")
        if storage not in ("rows", "columns"):
            _fail("value-invalid", f"storage={storage}", ln, index)
        self.check_dialect_values(kv, ln, index)
        if "name" in kv:
            if not NAME.match(kv["name"]):
                _fail("table-name-invalid", f'table name "{kv["name"]}"', ln, index)
            if kv["name"] in self.names:
                _fail("table-name-duplicate", f"two tables named {kv['name']}", ln, index)
            self.names.add(kv["name"])
        reference = kv.get("reference")
        if reference is not None and reference_escapes(reference):
            _fail("reference-escapes-dir", f"reference={reference}", ln, index)
        if storage == "columns" and not (reference and reference.endswith("/")):
            _fail("storage-columns-without-dir", "storage=columns needs reference= to a directory", ln, index)
        if "section-size" in kv and storage != "columns":
            d.append(diag("section-size-without-columns", "section-size= ignored without storage=columns", ln, index))
        delim = kv.get("delim", self.file_delim)
        quote = kv.get("quote", self.file_quote)
        self.check_prefix(delim, quote, ln, index)
        encoding = self.file_encoding
        if "encoding" in kv:
            known = decoder_for(kv["encoding"]) is not None
            if not known:
                d.append(diag("encoding-unknown", f"unknown encoding {kv['encoding']}; using UTF-8", ln, index))
            else:
                encoding = kv["encoding"]
            if (known and reference is None and not same_encoding(encoding, self.file_encoding)
                    and (not is_ascii_compatible(encoding) or not is_ascii_compatible(self.file_encoding))):
                _fail("encoding-mixed-inline", f"inline table in {encoding} inside a {self.file_encoding} file", ln,
                      index)
        null = kv.get("null", self.fl.get("null")) or None
        return Table(
            index=index, line=ln, keys=kv, name=kv.get("name"), rows=int(kv["rows"]),
            header=0 if kv.get("header") == "0" else 1, delim=delim, quote=quote, null_marker=null, encoding=encoding,
            reference=reference, storage=storage,
            section_size=int(kv["section-size"]) if "section-size" in kv and storage == "columns" else None,
            data_size=int(kv["data-size"]) if "data-size" in kv else None,
            columns_declared=int(kv["columns"]) if "columns" in kv else None,
            rows_read=0 if reference is None else None,
        )

    def directive(self, kw: str, payload: str, ln: int, t: Optional[Table]) -> None:
        doc, d = self.doc, self.d
        ti = t.index if t else None
        if kw.startswith("meta-"):
            key = kw[5:]
            if key in self.seen_meta:
                d.append(diag("meta-duplicate", f"meta-{key} repeated; the last wins", ln, ti))
            self.seen_meta.add(key)
            (t.meta if t else doc.meta)[key] = payload.strip()
            return
        if kw in ("sql-pre-data", "sql-post-data", "sql-dql"):
            token, _, statement = payload.partition(" ")
            if not token or not SQL_TOKEN.match(token):
                _fail("sql-dialect-missing", f"{kw} needs a dialect token first", ln, ti)
            dialect, version, known = split_dialect(token)
            if not known:
                d.append(diag("sql-unknown-dialect", f"unknown SQL dialect {token}", ln, ti))
            reference = None
            # sql.md#external-scripts-reference: a single reference=<path> token instead of a statement
            if statement.startswith("reference="):
                pairs, err = tokenize_kv(statement)
                if err or len(pairs) != 1:
                    _fail("kv-malformed", err or "reference= must be the only token after the dialect", ln, ti)
                reference = pairs[0][1]
                if not reference or reference_escapes(reference):
                    _fail("reference-escapes-dir", f"reference={reference}", ln, ti)
                statement = ""
            line = SqlLine(ln, kw[4:], token, dialect, version, known, statement, t.index if t else -1, reference)
            doc.sql.append(line)
            if t:
                t.sql.append(line)
            return
        if kw == "note":
            a = self.kv(payload, "note-malformed", ln, ti, warn_dupes=False)
            if "text" not in a:
                _fail("note-missing-text", "note without text=", ln, ti)
            if "row" in a and "key" in a:
                _fail("note-row-and-key", "note with both row= and key=", ln, ti)
            addressed = "col" in a or "row" in a or "key" in a
            if not t and addressed:
                _fail("note-address-in-file-block", "an addressed note before the first table", ln)
            rowish = "row" in a or "key" in a
            if not t:
                target = "file"
            elif rowish and "col" in a:
                target = "cell"
            elif "col" in a:
                target = "column"
            elif rowish:
                target = "row"
            else:
                target = "table"
            note = Note(ln, a, a["text"], a.get("col"), a.get("row"), a.get("key"), target)
            (t.notes if t else doc.notes).append(note)
            return
        if kw == "column":
            if not t:
                _fail("column-in-file-block", "column before the first table line", ln)
            t.columns.append(self.column(payload, ln, t))
            return
        if kw.startswith("agg-"):
            if not t:
                _fail("agg-in-file-block", f"{kw} before the first table line", ln)
            name = kw[4:]
            if name not in AGGS:
                d.append(diag("agg-unknown", f"unknown aggregate {kw}", ln, ti))
                return
            if name in t.aggregates:
                d.append(diag("agg-duplicate", f"{kw} repeated; the last wins", ln, ti))
            r = split_record(payload, delim_chars(t.delim), quote_char(t.quote))
            t.aggregates[name] = [payload] if isinstance(r, Unterminated) else r
            return
        if kw == "link":
            if not t:
                _fail("link-in-file-block", "link before the first table line", ln)
            a = self.kv(payload, "link-malformed", ln, ti, warn_dupes=False)
            if "href" not in a:
                _fail("link-missing-href", "link without href=", ln, ti)
            if "row" in a and "key" in a:
                _fail("link-row-and-key", "link with both row= and key=", ln, ti)
            if "col" not in a or ("row" not in a and "key" not in a):
                _fail("link-missing-address", "link needs col= and row= or key=", ln, ti)
            t.links.append(Link(ln, a, a["href"], a["col"], a.get("row"), a.get("key")))
            return
        if kw == "chart" or kw.startswith("chart-"):
            if not t:
                _fail("chart-in-file-block", f"{kw} before the first table line", ln)
            t.charts.append(self.chart(kw, payload, ln, t))
            return
        d.append(diag("keyword-unknown", f"unknown keyword {kw}", ln, ti))

    def column(self, payload: str, ln: int, t: Table) -> Column:
        d = self.d
        a = self.kv(payload, "column-malformed-attribute", ln, t.index)
        for k in a:
            if k not in COLUMN_ATTRS and not k.startswith("x-"):
                d.append(diag("column-unknown-attribute", f"unknown column attribute {k}=", ln, t.index))
        name = a.get("name")
        if name is not None and not NAME.match(name):
            _fail("column-name-invalid", f'column name "{name}"', ln, t.index)
        index = None
        if "index" in a:
            if not UINT.match(a["index"]):
                _fail("column-malformed-attribute", f"index={a['index']}", ln, t.index)
            index = int(a["index"])
        if a.get("materialized", "0") not in ("0", "1"):
            _fail("column-malformed-attribute", f"materialized={a['materialized']}", ln, t.index)
        formula = a.get("formula")
        computed = formula is not None
        if computed and index is not None:
            _fail("formula-index-forbidden", "a computed column has no index=", ln, t.index)
        if computed and t.header == 0:
            _fail("formula-requires-header", "computed columns need header=1", ln, t.index)
        if t.header == 1 and name is None:
            _fail("column-missing-name", "header=1 and the column has no name=", ln, t.index)
        if t.header == 0 and index is None and not computed:
            _fail("column-missing-index", "header=0 and the column has no index=", ln, t.index)
        if computed and ("default" in a or "required" in a):
            d.append(diag("computed-default-ignored", "default= and required= are ignored on a computed column", ln,
                          t.index))
        col = Column(ln, a, name, a.get("title"), index, a.get("type"), formula, computed, a.get("materialized") == "1")
        for k, x in enumerate(t.columns):
            if (name is not None and x.name == name) or (t.header == 0 and index is not None and x.index == index):
                d.append(diag("column-duplicate", f"two column lines for {name or index}; the last wins", ln, t.index))
                del t.columns[k]
                break
        return col

    def chart(self, kw: str, payload: str, ln: int, t: Table) -> Chart:
        if kw != "chart":
            engine = kw[6:]
            if engine == "vega":
                try:
                    json.loads(payload)
                except ValueError:
                    _fail("chart-vega-invalid-json", "chart-vega payload is not JSON", ln, t.index)
                return Chart(ln, engine, {}, None, None, payload, True)
            self.d.append(diag("chart-unknown-type", f"unknown chart engine {engine}", ln, t.index))
            return Chart(ln, engine, {}, None, None, payload, False)
        a = self.kv(payload, "kv-malformed", ln, t.index, warn_dupes=False)
        if "type" not in a:
            _fail("chart-missing-type", "chart without type=", ln, t.index)
        if "name" not in a:
            _fail("chart-missing-name", "chart without name=", ln, t.index)
        known = a["type"] in CHART_TYPES
        if not known:
            self.d.append(diag("chart-unknown-type", f"unknown chart type {a['type']}", ln, t.index))
        if any(c.name == a["name"] for c in t.charts):
            self.d.append(diag("chart-duplicate-name", f"two charts named {a['name']}", ln, t.index))
        return Chart(ln, None, a, a["type"], a["name"], None, known)

    def check_charts(self, t: Table) -> None:
        for ch in t.charts:
            if ch.engine is not None or not ch.known:
                continue
            used: set[str] = set()
            for k, v in ch.attrs.items():
                if k in ("type", "name") or k.startswith("x-") or k in MODIFIERS:
                    continue
                if k not in CHANNELS:
                    self.d.append(diag("chart-unknown-channel", f"unknown chart channel {k}=", ch.line, t.index))
                    continue
                used.add(k)
                for col in (v.split(",") if k == "tooltip" else [v]):
                    if col != "count()" and not any(c.name == col for c in t.columns):
                        _fail("chart-unknown-column", f"chart {ch.name}: {k}={col} has no column line", ch.line,
                              t.index)
            if not CHART_TYPES[ch.type](used):
                _fail("chart-missing-required-channel", f"chart {ch.name}: type={ch.type} lacks a required channel",
                      ch.line, t.index)

    def read_data(self, t: Table, start: int) -> int:
        d = self.d
        dec = self.file_decode if t.encoding == self.file_encoding else (decoder_for(t.encoding) or self.file_decode)
        delim = delim_chars(t.delim)
        quote = quote_char(t.quote)
        n = len(self.lines)

        def split(i: int) -> list[str]:
            r = split_record(self.text(i, dec), delim, quote)
            if isinstance(r, Unterminated):
                _fail("quoted-value-raw-newline", "a quoted value runs past the end of the line", i + 1, t.index)
            return r

        def is_table_line(i: int) -> bool:
            return self.is_sys(i) and self.split_sys(self.text(i))[0] == "table"

        i = start
        t.data_line = start + 1
        header = None
        if t.header == 1:
            header = split(i)
            i += 1
        records: list[list[str]] = []
        line_of: list[int] = []
        while len(records) < t.rows and i < n:
            if is_table_line(i):
                break
            if self.is_sys(i):
                d.append(diag("record-starts-with-prefix", f"record on line {i + 1} starts with the prefix", i + 1,
                              t.index))
            records.append(split(i))
            line_of.append(i + 1)
            i += 1
        extra = False
        while i < n and not is_table_line(i):
            if self.is_sys(i):
                text = self.text(i)
                kw, _ = self.split_sys(text)
                if kw != "--":
                    _fail("directive-after-data", f"{kw} after the data of table {t.label}", i + 1, t.index)
                self.doc.system_lines.append(SystemLine(i + 1, text, "--", t.index))
            else:
                records.append(split(i))
                line_of.append(i + 1)
                extra = True
            i += 1
        if len(records) != t.rows:
            d.append(diag("rows-mismatch", f"rows={t.rows} but {len(records)} records"
                                           f"{' (read on to the next table)' if extra else ''}", t.line, t.index))
        width = len(header) if header is not None else (len(records[0]) if records else None)
        t.width = width
        if width is not None:
            for k, r in enumerate(records):
                if len(r) == width:
                    continue
                if quote is None and len(r) > width:
                    _fail("quote-none-delimiter-in-value", "quote=none and a value contains the delimiter", line_of[k],
                          t.index)
                _fail("record-arity-mismatch", f"record has {len(r)} fields, the table has {width}", line_of[k],
                      t.index)
        t.data = TableData(header, records)
        t.rows_read = len(records)
        return i

    def finish_table(self, t: Table) -> None:
        d = self.d
        if t.reference is None and t.data is None and t.rows > 0:
            d.append(diag("rows-mismatch", f"rows={t.rows} but the table has no data", t.line, t.index))
        header = t.data.header if t.data else None
        physical = [c for c in t.columns if c.physical]
        if t.reference is None:
            if t.header == 1 and header is not None:
                for c in t.columns:
                    want = c.title if c.title is not None else c.name
                    if c.computed and not c.materialized:
                        if c.name in header:
                            _fail("computed-materialized-mismatch",
                                  f"computed column {c.name} has data but no materialized=1", c.line, t.index)
                        continue
                    if want not in header:
                        if c.computed:
                            _fail("computed-materialized-mismatch", f"materialized=1 but column {c.name} has no data",
                                  c.line, t.index)
                        if c.title is not None:
                            d.append(diag("column-title-header-mismatch", f'no header cell equals title "{c.title}"',
                                          c.line, t.index))
                        else:
                            d.append(diag("column-name-header-mismatch", f"no header cell equals name {c.name}",
                                          c.line, t.index))
                    else:
                        c.cell = header.index(want)
            elif t.header == 0:
                over = False
                for c in physical:
                    if c.index is None:
                        continue
                    if t.width is not None and c.index >= t.width:
                        over = True
                    else:
                        c.cell = c.index
                if over or (t.width is not None and len(physical) > t.width):
                    d.append(diag("column-count-mismatch", f"the column lines do not fit the {t.width} fields of the "
                                                           f"data", t.line, t.index))
            if t.columns_declared is not None and t.width is not None and t.columns_declared != t.width:
                d.append(diag("columns-mismatch", f"columns={t.columns_declared} but the data has {t.width}", t.line,
                              t.index))
        elif t.header == 0:
            for c in physical:
                c.cell = c.index

        declared = {c.name for c in t.columns if c.name is not None}
        stored = {c.name for c in physical if not c.computed} | set(header or [])
        computed_names = {c.name for c in t.columns if c.computed}
        for c in t.columns:
            unit = c.attrs.get("unit")
            if unit and unit.startswith("@") and unit[1:] not in declared:
                _fail("unit-unknown-column", f"unit={unit} names no column of the table", c.line, t.index)
            if c.formula is None:
                continue
            try:
                refs = parse_formula(c.formula)
            except FormulaError as e:
                _fail("formula-parse-error", f'formula "{c.formula}": {e}', c.line, t.index)
            for r in refs:
                if r in computed_names:
                    _fail("formula-references-computed", f"formula of {c.name} uses computed column {r}", c.line,
                          t.index)
                if r not in stored:
                    _fail("formula-unknown-reference", f"formula of {c.name} uses unknown column {r}", c.line, t.index)

        for c in t.columns:
            tpl = c.attrs.get("link")
            if tpl is None:
                continue
            pieces = parse_template(tpl)
            if pieces is None:
                d.append(diag("link-template-malformed", f"link= template of {c.name or c.index} has an unterminated {{",
                              c.line, t.index))
                continue
            for kind, ph in pieces:
                if kind != "ph" or ph == "$":
                    continue
                ok = (t.header == 0) if UINT.match(ph) else (any(x.name == ph for x in physical) or ph in (header or []))
                if not ok:
                    d.append(diag("link-unknown-column", f"link= placeholder {{{ph}}} names no stored column", c.line,
                                  t.index))
                    break

        slots = t.width if t.width is not None else t.columns_declared
        for name, values in t.aggregates.items():
            if slots is not None and len(values) > slots:
                d.append(diag("agg-arity-mismatch", f"agg-{name} has {len(values)} values for {slots} columns",
                              None, t.index))
            for pos, v in enumerate(values):
                if v == "":
                    continue
                c = next((x for x in t.columns if x.cell == pos), None)
                if not c or not c.type:
                    continue
                if (name in NUMERIC_AGGS and c.type not in NUMERIC) or (name in STRING_AGGS and c.type != "string"):
                    d.append(diag("agg-type-mismatch", f"agg-{name} on {c.type} column {c.name or pos}", None,
                                  t.index))

        self.check_charts(t)
        if t.data:
            d.extend(resolve_addresses(t))
            d.extend(data_checks(t))
