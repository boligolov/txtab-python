"""Bytes of a .txtab file -> Doc: the core of Text Tables 1.

The rules come from data/core.json, the vocabulary of the specification. Values stay as written: only nulls become None,
and escapes are decoded where a column asks for it. The first FAIL ends the reading and is Doc.error.
"""

from __future__ import annotations

import base64
import datetime
import functools
import json
import os
import re
from typing import Any, Callable, Optional

from .errors import CORE as VOCAB, Diagnostic, Fail

LINES, KINDS, NAMES_OF, CODES = VOCAB["lines"], VOCAB["kinds"], VOCAB["names"], VOCAB["codes"]
NATIVE, DESCRIBED = VOCAB["native"], VOCAB["described"]
KEYWORD = re.compile(VOCAB["file"]["keyword_pattern"])
BOOLEAN = VOCAB["types"]["boolean"]
ESCAPES = {k[1]: v for k, v in NAMES_OF["escape"]["backslash"].items()}
RECOGNIZED_BY = VOCAB["file"]["recognized_by"].encode()
UTF8_LABELS = set(KINDS["encoding"]["utf8_labels"])
CUSTOM = VOCAB["file"]["custom_prefix"]
SQL_TYPE = "sql-type-"
"""A key that starts so ends with a dialect."""


# WHATWG labels -> Python codecs, where the names differ or Python's codec of the same name is another one
CODECS = {**dict.fromkeys(["iso-8859-1", "iso8859-1", "latin1", "l1", "ascii", "us-ascii", "windows-1252", "cp1252", "x-cp1252"], "cp1252"),
          **dict.fromkeys(["iso-8859-9", "latin5", "windows-1254", "cp1254"], "cp1254"), **{f"windows-{n}": f"cp{n}" for n in (1250, 1251, 1253, 1255, 1256, 1257, 1258)},
          **dict.fromkeys(["gbk", "gb2312", "gb18030", "x-gbk"], "gb18030"), **dict.fromkeys(["shift_jis", "shift-jis", "sjis", "windows-31j"], "cp932"),
          **dict.fromkeys(["euc-kr", "ks_c_5601-1987", "windows-949"], "cp949"), **dict.fromkeys(["utf-16", "utf-16le"], "utf-16-le"), "utf-16be": "utf-16-be",
          "big5": "big5hkscs", "ibm866": "cp866", "cp866": "cp866", "866": "cp866", "macintosh": "mac_roman", "x-mac-cyrillic": "mac_cyrillic", "cp1250": "cp1250", "cp1251": "cp1251",
          **{n: n for n in ("koi8-r", "koi8-u", "euc-jp", "iso-2022-jp")}, **{f"iso-8859-{n}": f"iso8859-{n}" for n in (2, 3, 4, 5, 6, 7, 8, 10, 13, 14, 15, 16)}}


def codec_of(label: str) -> Optional[str]:
    """Python codec for an encoding= label, None when it is not known."""
    label = label.strip().lower()
    return "utf-8" if label in UTF8_LABELS else CODECS.get(label)


def key_def(kind, key):
    """What core.json says about a key of a line; None: it is not known."""
    if key in LINES[kind].get("keys", {}):
        return LINES[kind]["keys"][key]
    for start, d in LINES[kind].get("dialect_keys", {}).items():
        if key.startswith(start) and is_dialect(key[len(start):]):
            return d
    return None


def is_dialect(s):
    """Is it written like a SQL dialect? It may be one that is not known."""
    return bool(re.fullmatch(VOCAB["sql"]["dialect_pattern"], s))


def is_list(kind, key):
    return (key_def(kind, key) or {}).get("list", False)


def fits(kind, v):
    """Is v allowed by core.json's kinds[kind]?"""
    k = KINDS[kind]
    if "one_of" in k:
        return v in k["one_of"]
    if "pattern" in k and not re.fullmatch(k["pattern"], v):
        return False
    if k.get("ordered"):
        first, last = map(int, v.split("-"))
        return first <= last
    if "base_names" in k:
        return type_of({"type": v}) is not None
    if "names" in k:
        at = VOCAB
        for part in k["names"].strip("/").split("/"):
            at = at[part]
        return v in at or (0 < len(v) <= k.get("max_chars", 0) and not any(c in v for c in k["excluded_chars"]))
    return True


def type_of(attrs):
    """type= as (name, {param: number}, is array), or None when there is none or it is unknown."""
    return _type_of(attrs.get("type", ""))


@functools.lru_cache(4096)
def _type_of(text):
    m = re.fullmatch(r"([a-z0-9]+)(?:\(([0-9,]+)\))?(\[\])?", text)
    if not m or not re.fullmatch(KINDS["type"]["pattern"], m[0]) or m[1] not in VOCAB["types"]:
        return None
    names, given = VOCAB["types"][m[1]].get("params", []), [int(x) for x in m[2].split(",")] if m[2] else []
    if len(given) > len(names):
        return None
    p = dict(zip(names, given))
    for n, v in p.items():
        d = VOCAB["type_params"][n]
        if v < d["min"] or v > d.get("max", v) or v > p.get(d.get("not_above"), v):
            return None
    if p:
        for n in names[len(given):]:
            if "default" in VOCAB["type_params"][n]:
                p[n] = VOCAB["type_params"][n]["default"]
    return m[1], p, bool(m[3])


class Raw(str):
    """A number in a JSON array, as written."""


def elements(v):
    """Elements of an array value, or None when it is not a JSON array."""
    def no(x):
        raise ValueError(x)
    try:
        a = json.loads(v, parse_int=Raw, parse_float=Raw, parse_constant=no)
    except (ValueError, RecursionError):
        return None
    return a if isinstance(a, list) else None


def value_fits(attrs, v):
    """Does a value that is not null fit the column's type?"""
    t = type_of(attrs)
    if t is None:
        return True
    name, p, array = t
    if not array:
        return scalar_fits(name, p, attrs, v)
    a = elements(v)
    if a is None:
        return False
    for x in a:
        if x is None or name == "json":
            continue
        if name == "boolean":
            good = isinstance(x, bool)
        elif name in ("byte", "short", "int", "long", "decimal", "float", "double"):
            good = isinstance(x, Raw) or x in ("NaN", "Infinity", "-Infinity") if isinstance(x, str) else False
            good = good and scalar_fits(name, p, attrs, x)
        else:
            good = isinstance(x, str) and not isinstance(x, Raw) and scalar_fits(name, p, attrs, x)
        if not good:
            return False
    return True


def scalar_fits(name, p, attrs, v):
    d = VOCAB["types"][name]
    if name == "boolean":
        return v in attrs.get("true", d["true"]) or v in attrs.get("false", d["false"])
    if name == "json":
        def no(x):
            raise ValueError(x)
        try:
            json.loads(v, parse_constant=no, parse_int=Raw, parse_float=Raw)
        except (ValueError, RecursionError):
            return False
        return True
    if "pattern" in d and not re.fullmatch(d["pattern"], v):
        return False
    if "min" in d:
        low, high = (0, int(d["unsigned_max"])) if attrs.get("unsigned") == "1" else (int(d["min"]), int(d["max"]))
        digits = v.lstrip("-").lstrip("0")
        return len(digits) < 25 and low <= int(v) <= high
    if name in ("date", "datetime", "datetimetz"):
        try:
            datetime.date(*map(int, v[:10].split("-")))
        except ValueError:
            return False
    if "length" in p:
        return (len(base64.b64decode(v)) if name == "binary" else len(v)) <= p["length"]
    if "precision" in p:
        whole, _, part = v.lstrip("-").partition(".")
        return len(whole.lstrip("0")) <= p["precision"] - p["scale"] and len(part.rstrip("0")) <= p["scale"]
    if "fraction" in p:
        m = re.search(r"\.([0-9]+)", v)
        return m is None or len(m[1].rstrip("0")) <= p["fraction"]
    return True


class Attrs(dict):
    """Keys of a line, as written; a list key has a list."""

    line: int = 0


class Table:
    def __init__(self, implicit: bool = False):
        self.implicit = implicit
        """A file without # table lines has one implicit table."""
        self.position = 0
        self.line = 0
        self.name: Optional[str] = None
        self.keys: Attrs = Attrs()
        """The keys of the # table line."""
        self.rows: Optional[int] = None
        """rows=, the number of records the file claims."""
        self.header = 1
        self.reference: Optional[str] = None
        self.encoding: Optional[str] = None
        self.delim: Optional[str] = None
        self.quote: Optional[str] = None
        self.null: Optional[list[str]] = None
        self.meta: dict[str, str] = {}
        self.columns: dict[Any, Attrs] = {}
        """Attributes of the described columns, by name, or by index with header=0."""
        self.header_cells: Optional[list[str]] = None
        self.records: list[list[Optional[str]]] = []
        self.read = True
        """False: the data is in another file that could not be read."""
        self.width: Optional[int] = None
        self.bindings: dict[str, Optional[int]] = {}
        """Position in the data by column name; None: described, but not in the data."""
        self.by_pos: dict[int, Attrs] = {}
        self.primary_key: Optional[list[str]] = None
        self.unique: list[list[str]] = []
        self.index: list[list[str]] = []
        self.foreign_keys: list[dict] = []
        """{"columns", "table", "target"} and, when written, "on_delete" and "on_update"."""
        self.labels: dict[str, dict[str, str]] = {}
        self.aggregates: dict[str, list[str]] = {}
        self.parsed: dict[str, list] = {}
        self.links: dict[str, list[Optional[str]]] = {}
        self.limits: dict[str, dict[str, str]] = {}
        """By column, its constraints that make sense: min, max, len-min, len-max, pattern."""
        self.by_name = False
        """The data is in column files: their names are the header row, and columns bind by name."""
        # lines kept until the whole file is read
        self.fk_lines: list[tuple[int, dict]] = []
        self.sets: list[tuple[str, int, Optional[list[str]]]] = []
        self.label_lines: list[tuple[int, str, str, str]] = []
        self.ext_lines: list[tuple[str, str, int]] = []
        self.set_lines: dict[tuple, int] = {}
        self.bound = False
        self.readers: list[Callable] = []

    @property
    def label(self) -> str:
        return self.name if self.name is not None else f"table {self.position}"


class Doc:
    def __init__(self) -> None:
        self.recognized = False
        self.ok = False
        self.error: Optional[Diagnostic] = None
        self.diagnostics: list[Diagnostic] = []
        """Everything reported, the error included; what only a validator reports has validator_only."""
        self.version: Optional[str] = None
        self.first_line: dict = {}
        self.meta: dict[str, str] = {}
        self.tables: list[Table] = []
        self.notes: list[dict] = []
        """{"table", "col", "row", "text", ...}; table None: about the file."""
        self.sql: list[dict] = []
        """{"table", "keyword", "dialect", "line"} and "statement" or "reference"."""
        self.known: dict = {}
        self.open: Optional[Callable[[str], Optional[bytes]]] = None
        """Reads a file the document refers to; None when it cannot be read."""
        self.ext_lines: list[tuple[str, str, int]] = []

    def report(self, code: str, line: int = 0, detail: str = "") -> None:
        self.diagnostics.append(Diagnostic(code, line, detail))

    @property
    def warnings(self) -> list[Diagnostic]:
        return [d for d in self.diagnostics if d.severity != "FAIL"]

    @property
    def verified(self) -> bool:
        """What `txtab verify` says: readable, and nothing that fails a validator."""
        return self.ok and not any(d.fails_verify for d in self.diagnostics)

    def table(self, name: str) -> Table:
        return next(t for t in self.tables if t.name == name)


def tokens(payload, line):
    """key=value tokens; returns list of (key, value)."""
    out, i, n = [], 0, len(payload)
    while i < n:
        if payload[i] == " ":
            i += 1
            continue
        j = i
        while j < n and payload[j] not in " =":
            j += 1
        if j >= n or payload[j] != "=":
            raise Fail("kv-malformed", line, f"token without '=': {payload[i:j]}")
        if i == j:
            raise Fail("kv-malformed", line, "token without a key")
        key, j = payload[i:j], j + 1
        if j < n and payload[j] == '"':
            j += 1
            buf = []
            while True:
                if j >= n:
                    raise Fail("kv-malformed", line, "unterminated quote")
                if payload[j] == '"':
                    if j + 1 < n and payload[j + 1] == '"':
                        buf.append('"')
                        j += 2
                        continue
                    j += 1
                    break
                buf.append(payload[j])
                j += 1
            value = "".join(buf)
            if j < n and payload[j] != " ":
                raise Fail("kv-malformed", line, "text after a closing quote")
        else:
            k = j
            while k < n and payload[k] != " ":
                k += 1
            value, j = payload[j:k], k
        out.append((key, value))
        i = j
    return out


NOTE_TOKEN = re.compile(r'([a-z][a-z0-9-]*)=("(?:[^"]|"")*"|[^" ][^ ]*|)(?: +|$)')


def note_of(payload):
    """-> (keys, text, repeated keys). Never fails."""
    keys, again, s = {}, 0, payload.strip(" ")
    while m := NOTE_TOKEN.match(s):
        k, v = m[1], m[2]
        if k not in LINES["note"]["keys"] and not k.startswith(CUSTOM):
            break
        v = v[1:-1].replace('""', '"') if v[:1] == '"' else v
        if is_list("note", k):
            keys.setdefault(k, []).append(v)
        else:
            again += k in keys and not k.startswith(CUSTOM)
            keys[k] = v
        s = s[m.end():]
    if s == "--" or s.startswith("-- "):
        s = s[3:]
    return keys, s.strip(" "), again


LABEL = re.compile(r' *col=([^ ]+) +("(?:[^"]|"")*"|[^" ][^ ]*) +([^ ].*)')


def split_line(s, delim, quote, line):
    """Fields of one inline line (RFC 4180 within the line)."""
    fields, p, n = [], 0, len(s)
    while True:
        if quote is not None and p < n and s[p] == quote:
            p += 1
            buf = []
            while True:
                if p >= n:
                    raise Fail("quote-malformed", line, "no closing quote on the line")
                c = s[p]
                if c == quote:
                    if p + 1 < n and s[p + 1] == quote:
                        buf.append(quote)
                        p += 2
                        continue
                    p += 1
                    break
                buf.append(c)
                p += 1
            fields.append("".join(buf))
            if p >= n:
                return fields
            if s[p] == delim:
                p += 1
                continue
            raise Fail("quote-malformed", line, "text after closing quote")
        e = s.find(delim, p)
        if e < 0:
            fields.append(s[p:])
            return fields
        fields.append(s[p:e])
        p = e + 1


def csv_records(text, delim, quote):
    """RFC 4180 records of an external file; quoted fields may span lines. Yields (line, fields)."""
    p, n, line = 0, len(text), 1
    while p < n:
        start_line, fields = line, []
        while True:
            if quote is not None and p < n and text[p] == quote:
                p += 1
                buf = []
                while True:
                    if p >= n:
                        raise Fail("quote-malformed", start_line, "unterminated (external)")
                    c = text[p]
                    if c == quote:
                        if p + 1 < n and text[p + 1] == quote:
                            buf.append(quote)
                            p += 2
                            continue
                        p += 1
                        break
                    if c == "\n":
                        line += 1
                    buf.append(c)
                    p += 1
                fields.append("".join(buf))
                if p >= n:
                    break
                if text[p] == delim:
                    p += 1
                    continue
                if text[p] == "\n":
                    p += 1
                    line += 1
                    break
                if text.startswith("\r\n", p):
                    p += 2
                    line += 1
                    break
                raise Fail("quote-malformed", start_line, "text after closing quote (external)")
            s = p
            while p < n and text[p] != delim and text[p] != "\n":
                p += 1
            val = text[s:p]
            if p < n and text[p] == delim:
                fields.append(val)
                p += 1
                continue
            if val.endswith("\r"):
                val = val[:-1]
            fields.append(val)
            if p < n:
                p += 1
                line += 1
            break
        yield start_line, fields


def unescape(v):
    out, i, n = [], 0, len(v)
    while i < n:
        c = v[i]
        if c == "\\" and i + 1 < n and v[i + 1] in ESCAPES:
            out.append(ESCAPES[v[i + 1]])
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def unsafe_path(path):
    if any(re.fullmatch(p, path) for p in KINDS["path"]["unsafe_patterns"]):
        return True
    depth = 0
    for seg in path.split("/"):
        if seg == "..":
            depth -= 1
            if depth < 0:
                return True
        elif seg not in ("", "."):
            depth += 1
    return False


def parse_core(data: bytes, base_dir: Optional[str] = None, known: Optional[dict] = None) -> Doc:
    """known: what extensions add, {"table": keys, "column": keys, "lines": keywords or prefixes with *}; not reported as unknown.
    Also "open": path -> bytes or None, instead of the disk, and "columns": table -> records of column files, or None."""
    doc = Doc()
    doc.known = known or {}
    doc.ext_lines = []  # (keyword, payload, line) of the file block
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    nl = data.find(b"\n")
    raw1 = data if nl < 0 else data[:nl]
    if raw1.endswith(b"\r"):
        raw1 = raw1[:-1]
    if not raw1.startswith(RECOGNIZED_BY):
        return doc
    doc.recognized = True
    try:
        _parse(doc, data, raw1, base_dir)
        doc.ok = True
    except Fail as f:
        doc.error = f.diagnostic
        doc.diagnostics.append(f.diagnostic)
    return doc


def _parse(doc, data, raw1, base_dir):
    warn = doc.report
    if any(b >= 0x80 for b in raw1):
        raise Fail("first-line-not-ascii", 1)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise Fail("encoding-invalid-bytes", data[: e.start].count(b"\n") + 1)
    if "\0" in text:
        raise Fail("encoding-invalid-bytes", text[: text.index("\0")].count("\n") + 1, "U+0000")

    def kv(kind, payload, line):
        seen, out = set(), Attrs()
        out.line = line
        for k, v in tokens(payload, line):
            if is_list(kind, k):
                out.setdefault(k, []).append(v)
                continue
            if k in seen and not k.startswith(CUSTOM):
                warn("key-duplicate", line, k)
            seen.add(k)
            out[k] = v
        return out

    def check_keys(kind, attrs, line):
        """The `check keys` step: returns the keys that count."""
        spec, out = LINES[kind], Attrs()
        out.line = line
        for k, v in attrs.items():
            if k.startswith("x-"):
                out[k] = v
            elif k in spec.get("misplaced_keys", ()):
                warn("key-misplaced", line, k)
            elif not (d := key_def(kind, k)):
                if k not in doc.known.get(kind, ()):
                    warn(spec["unknown_key"], line, k)
                out[k] = v
            else:
                if not all(fits(d["kind"], x) for x in (v if d.get("list") else [v])):
                    code = d.get("invalid", "value-invalid")
                    if CODES[code]["severity"] == "FAIL":
                        raise Fail(code, line, f"{k}={v}")
                    warn(code, line, f"{k}={v}")
                    if d.get("list"):
                        out[k] = [x for x in v if fits(d["kind"], x)]
                        continue
                if "unsafe" in d and unsafe_path(v):
                    raise Fail(d["unsafe"], line, v)
                if "only_with" in d and d["only_with"] not in attrs:
                    warn("key-misplaced", line, k)
                    continue
                out[k] = v
        return out

    # first line
    first = kv("first line", raw1.decode("ascii")[2:], 1)
    doc.version = first["texttables"]
    if doc.version != "1":
        warn("version-unknown", 1, doc.version)
    first = check_keys("first line", first, 1)
    doc.first_line = {k: v for k, v in first.items() if k in LINES["first line"]["keys"] and k != "texttables"}
    f_null = first.get("null", [])
    tables_claim = int(first["tables"]) if "tables" in first else None

    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()  # a line break after the last line
    lines = [l[:-1] if l.endswith("\r") else l for l in lines]

    file_cols, file_fks, file_sets, file_labels, file_meta = {}, [], [], [], {}
    names = set()
    cur = None  # Table, or None while in the file block
    in_data = False

    def starts_data(t):
        return t is not None and t.header == 0 and t.reference is None

    def is_system(s):
        return s == "#" or s.startswith("# ")

    def first_token(s):
        rest = s[2:]
        sp = rest.find(" ")
        return (rest, "") if sp < 0 else (rest[:sp], rest[sp + 1:])

    def add_column(table_header, attrs, line, target):
        attrs = check_keys("column", attrs, line)
        if table_header == 1 and "name" not in attrs:
            raise Fail("column-missing-name", line)
        if table_header == 0 and "index" not in attrs:
            raise Fail("column-missing-index", line)
        if attrs.get("type") == "boolean" and set(attrs.get("true", BOOLEAN["true"])) & set(attrs.get("false", BOOLEAN["false"])):
            raise Fail("value-invalid", line, "true/false overlap")
        written = [k for k in attrs if not (attrs[k] == "0" and LINES["column"]["keys"].get(k, {}).get("kind") == "flag")]
        for k in written:
            if set(LINES["column"]["keys"].get(k, {}).get("excludes", ())) & set(written):
                raise Fail("value-invalid", line, f"{k} with another default")
        for k in attrs:
            if k.startswith(SQL_TYPE) and key_def("column", k) and k[len(SQL_TYPE):].partition("-")[0] not in VOCAB["sql"]["dialects"]:
                warn("sql-dialect-unknown", line, k)
        ident = attrs["name"] if table_header == 1 else int(attrs["index"])
        same = [i for i, a in target.items() if i == ident or ("name" in attrs and a.get("name") == attrs["name"])]
        if same:
            warn("column-duplicate", line, str(ident))
        for i in same:
            del target[i]
        target[ident] = attrs

    def foreign_key(payload, line):
        a = check_keys("foreign-key", kv("foreign-key", payload, line), line)
        fk = {"columns": a["columns"].split(",") if "columns" in a else None, "references": a.get("references"), "on-delete": a.get("on-delete"), "on-update": a.get("on-update")}
        return line, fk

    def directive(s, line, block_meta, table):
        kw, payload = first_token(s)
        if not KEYWORD.fullmatch(kw):
            raise Fail("keyword-malformed", line, kw)
        if kw == "column":
            attrs = kv("column", payload, line)
            if table is None:
                add_column(1, attrs, line, file_cols)  # validate now; they bind if the table is implicit
            else:
                add_column(table.header, attrs, line, table.columns)
        elif kw == "foreign-key":
            (file_fks if table is None else table.fk_lines).append(foreign_key(payload, line))
        elif kw in ("unique", "index"):
            a = check_keys(kw, kv(kw, payload, line), line)
            (file_sets if table is None else table.sets).append((kw, line, a["columns"].split(",") if "columns" in a else None))
        elif kw == "value":
            m = LABEL.fullmatch(payload.rstrip(" "))
            if not m or not fits("identifier", m[1]):
                return warn("label-malformed", line)
            v = m[2][1:-1].replace('""', '"') if m[2][0] == '"' else m[2]
            (file_labels if table is None else table.label_lines).append((line, m[1], v, m[3]))
        elif kw == "note":
            add_note(payload, line, table)
        elif kw.startswith("sql-") and kw in LINES:
            sql_line(kw, payload, line, table)
        elif kw in ("page", "header"):
            warn("page-mismatch", line)  # in a block
        elif kw.startswith("meta-"):
            key = kw[5:]
            if key in block_meta:
                warn("meta-duplicate", line, key)
            block_meta[key] = payload.strip(" \t")
        elif any(kw == k or k[-1] == "*" and kw.startswith(k[:-1]) for k in doc.known.get("lines", ())):
            (doc.ext_lines if table is None else table.ext_lines).append((kw, payload, line))
        else:
            warn("keyword-unknown", line, kw)

    def add_note(payload, line, table, row=None):
        keys, text, again = note_of(payload)
        for _ in range(again):
            warn("key-duplicate", line)
        doc.notes.append({"table": table.position if table else None, "col": None, "row": None, "above": row, "line": line, **keys, "text": text})

    def sql_line(kw, payload, line, table):
        dialect, _, st = payload.strip(" ").partition(" ")
        st, script = st.strip(" "), VOCAB["sql"]["script_key"]
        entry = {"table": table.position if table else None, "keyword": kw, "dialect": dialect, "line": line}
        if not is_dialect(dialect) or not st:
            return warn("sql-malformed", line)
        if st.startswith(script + "="):
            try:
                toks = tokens(st, line)
            except Fail:
                toks = []
            if len(toks) != 1 or not toks[0][1]:
                return warn("sql-malformed", line)
            if unsafe_path(toks[0][1]):
                raise Fail("reference-escapes-dir", line, toks[0][1])
            entry["reference"] = toks[0][1]
        else:
            entry["statement"] = st
        if dialect.partition("-")[0] not in VOCAB["sql"]["dialects"]:
            warn("sql-dialect-unknown", line, dialect)
        doc.sql.append(entry)

    def new_table(payload, line):
        t = Table()
        t.position, t.line = len(doc.tables), line
        a = check_keys("table", kv("table", payload, line), line)
        if a.get("name") in names:
            raise Fail("table-name-duplicate", line, a["name"])
        t.keys = a
        t.name = a.get("name")
        if t.name is not None:
            names.add(t.name)
        t.rows = int(a["rows"]) if "rows" in a else None
        t.header = int(a.get("header", LINES["table"]["keys"]["header"]["default"]))
        t.primary_key = a["primary-key"].split(",") if "primary-key" in a else None
        t.reference, t.encoding = a.get("reference"), a.get("encoding")
        t.delim, t.quote, t.null = a.get("delim"), a.get("quote"), a.get("null")
        doc.tables.append(t)
        prepare(t, line)
        return t

    def prepare(t, line):
        kind = NATIVE if t.reference is None else DESCRIBED
        delim_v = t.delim or first.get("delim")
        t.delim_written = delim_v is not None
        delim_v, quote_v = delim_v or kind["delim"], t.quote or first.get("quote") or kind["quote"]
        t.d = NAMES_OF["delim"].get(delim_v, delim_v)
        t.q = NAMES_OF["quote"].get(quote_v, quote_v)
        if t.d == t.q:
            raise Fail("value-invalid", line, "delim equals quote")
        if t.reference is not None and not t.delim_written and not t.reference.endswith("/"):
            warn("delim-missing", line, t.reference)
        t.markers = set(t.null if t.null is not None else f_null)
        t.page = None  # [first, last, line] of the open page
        t.prev_page = False

    def bind(t):
        """Positions of declared columns, once the header row (or the data) is known."""
        t.by_pos, t.bound = {}, True
        if t.header == 1:
            cells = t.header_cells or []
            for a in t.columns.values():
                key = a["name"] if t.by_name else a.get("title", a["name"])
                pos = cells.index(key) if key in cells else None
                if pos in t.by_pos:
                    warn("column-duplicate", a.line, a["name"])
                    pos = None
                t.bindings[a["name"]] = pos
                if pos is not None:
                    t.by_pos[pos] = a
        else:
            for ident, a in t.columns.items():
                if "name" in a:
                    t.bindings[a["name"]] = ident if t.width is None or ident < t.width else None
                t.by_pos.setdefault(ident, a)
        t.readers = [value_reader(t, i) for i in range(t.width or 0)]

    def value_reader(t, pos):
        """The function that turns a field of this column into its value."""
        a = t.by_pos.get(pos, {})
        typ, escaped = type_of(a), a.get("escape") == "backslash"
        boolean = typ is not None and typ[0] == "boolean" and not typ[2]
        tokens_ = {*a.get("true", BOOLEAN["true"]), *a.get("false", BOOLEAN["false"])} if boolean else set()
        nulls = t.markers | set(a.get("null", []))
        if typ is not None and (typ[2] or not VOCAB["types"][typ[0]].get("empty")):
            nulls.add("")   # there is no empty number or date
        nulls -= tokens_
        if not escaped:
            return lambda f: None if f in nulls else f
        return lambda f: None if f in nulls else unescape(f)

    def add_record(t, fields, line):
        if t.header == 1 and t.header_cells is None:
            t.header_cells = fields
            t.width = len(fields)
            bind(t)
            return
        if t.width is None:
            t.width = len(fields)
            bind(t)
        if len(fields) != t.width:
            raise Fail("record-arity-mismatch", line, f"{len(fields)} instead of {t.width}" + (f", in {t.reference}" if t.reference else ""))
        t.records.append([f(v) for f, v in zip(t.readers, fields)])

    def close_page(t):
        if t.page is not None:
            first_i, last_i, line = t.page
            if last_i - first_i + 1 != len(t.records) - first_i:
                warn("page-mismatch", line)
            t.page = None

    def open_file(ref):
        if base_dir is None:
            return None
        path = os.path.normpath(os.path.join(base_dir, *ref.split("/")))
        return open(path, "rb").read() if os.path.isfile(path) else None

    def read_reference(t):
        rows = doc.known["columns"](t, warn, decode) if "columns" in doc.known else None
        if rows is not None:
            for fields in rows:
                add_record(t, fields, 0)
            return
        raw = doc.known.get("open", open_file)(t.reference)
        if raw is None:
            warn("reference-not-found", t.line, t.reference)
            t.read = False
            return
        body = decode(t, raw)
        if body is None:
            warn("encoding-unsupported", t.line, t.encoding or "")
            t.read = False
            return
        for line, fields in csv_records(body, t.d, t.q):
            add_record(t, fields, line)

    def decode(t, raw):
        """Text of a file of the table, or None when its encoding is not known."""
        for mark, name in ((b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")):
            if raw.startswith(mark):
                raw, codec = raw[len(mark):], name
                break
        else:
            codec = codec_of(t.encoding or "utf-8")
        if codec is None:
            return None
        try:
            body = raw.decode(codec)
        except UnicodeDecodeError:
            raise Fail("encoding-invalid-bytes", t.line, t.reference)
        if "\0" in body:
            raise Fail("encoding-invalid-bytes", t.line, t.reference)
        return body

    def finish(t):
        if t is None:
            return
        if t.reference is not None:
            read_reference(t)
        close_page(t)
        if not t.bound:
            bind(t)
        if t.read:
            if t.header == 1:
                cells = t.header_cells
                for a in t.columns.values() if cells is not None else ():
                    if (a["name"] if t.by_name else a.get("title", a["name"])) not in cells:
                        warn("column-title-header-mismatch" if "title" in a and not t.by_name else "column-name-header-mismatch", a.line, a["name"] if t.by_name else a.get("title", a["name"]))
            else:
                for ident, a in t.columns.items():
                    if t.width is not None and ident >= t.width:
                        warn("column-count-mismatch", a.line, str(ident))
            if t.rows is not None and t.rows != len(t.records):
                warn("rows-mismatch", t.line, f"rows={t.rows}, records {len(t.records)}")
        declared = {a.get("name") for a in t.columns.values()}
        for a in t.columns.values():
            u = a.get("unit", "")
            if u.startswith("@") and u[1:] not in declared:
                raise Fail("unit-unknown-column", a.line, u)

    def page_line(t, payload, line):
        close_page(t)
        attrs = check_keys("page", kv("page", payload, line), line)
        t.prev_page = True
        if "rows" not in attrs:
            warn("page-mismatch", line)
            return
        first_i, last_i = map(int, attrs["rows"].split("-"))
        bad = first_i != len(t.records)
        if "table" in attrs:
            bad |= attrs["table"] != (t.name if t.name is not None else str(t.position))
        if bad:
            warn("page-mismatch", line)
            return
        t.page = [first_i, last_i, line]

    def header_line(t, payload, line):
        if not t.prev_page or t.header != 1 or split_line(payload, t.d, t.q, line) != t.header_cells:
            warn("page-mismatch", line)

    block_meta = file_meta
    for idx in range(1, len(lines)):
        s, lineno = lines[idx], idx + 1
        if is_system(s):
            tok, payload = first_token(s) if s.strip(" ") != "#" else ("--", "")
            if tok == "--" or tok.startswith(CUSTOM):
                continue
            if tok == "table":
                if in_data and cur.implicit:
                    raise Fail("data-in-file-block", lineno)
                if cur is None and (file_cols or file_fks or file_sets or file_labels):
                    raise Fail("column-in-file-block", lineno)
                finish(cur)
                cur = new_table(payload, lineno)
                block_meta = cur.meta
                in_data = False
            elif tok == "page" and (in_data or starts_data(cur)):
                in_data = True
                page_line(cur, payload, lineno)
                continue
            elif in_data and tok == "note":
                add_note(payload, lineno, cur, len(cur.records) - 1 if cur.records else None)
                continue
            elif in_data and tok == "header":
                header_line(cur, payload, lineno)
            elif in_data:
                raise Fail("directive-after-data", lineno, tok)
            else:
                directive(s, lineno, block_meta, cur)
            if cur is not None:
                cur.prev_page = False
            continue
        # a record
        if s == "" and not in_data:
            continue
        if cur is None:
            cur = Table(implicit=True)
            cur.position = 0
            cur.meta = dict(file_meta)
            cur.columns = file_cols
            cur.fk_lines, cur.sets, cur.label_lines = file_fks, file_sets, file_labels
            cur.ext_lines, doc.ext_lines = doc.ext_lines, []
            doc.tables.append(cur)
            prepare(cur, lineno)
        if cur.reference is not None:
            raise Fail("data-in-reference-table", lineno)
        if cur.width is None and not cur.delim_written and not s.startswith(cur.q or "\n"):
            if cur.d not in s and any(c in s for c in NATIVE["delim_suspects"]):
                warn("delim-missing", lineno)
        in_data = True
        cur.prev_page = False
        add_record(cur, split_line(s, cur.d, cur.q, lineno), lineno)
    finish(cur)
    doc.meta = file_meta
    if tables_claim is not None and tables_claim != len(doc.tables):
        warn("tables-mismatch", 1, f"tables={tables_claim}, found {len(doc.tables)}")
    resolve_keys(doc, warn)
    check_primary_keys(doc)
    check_values(doc)
    resolve_notes(doc, warn)


def resolve_notes(doc, warn):
    implicit = len(doc.tables) == 1 and doc.tables[0].implicit
    for n in doc.notes:
        above, key, row, col = n.pop("above"), n.get("key"), n["row"], n["col"]
        line = n["line"]
        if col is None and row is None and key is None:
            n["row"] = above
            continue
        if n["table"] is None and implicit:
            n["table"] = 0
        t = None if n["table"] is None else doc.tables[n["table"]]
        if t is not None and not t.read:
            continue
        good = t is not None and not (row is not None and key is not None)
        if good and col is not None:
            names = [a.get("name") for a in t.columns.values()]
            good = col in names or (col in (t.header_cells or []) if t.header else
                                    re.fullmatch("[0-9]+", col) is not None and int(col) < (t.width or 0))
        if good and row is not None:
            good = re.fullmatch("[0-9]+", row) is not None and int(row) < len(t.records)
            n["row"] = int(row) if good else row
        elif good and key is not None:
            pos = [t.bindings.get(c) for c in t.primary_key or []]
            hit = [i for i, r in enumerate(t.records) if [r[p] for p in pos] == key] if pos and None not in pos else []
            good = bool(hit)
            n["row"] = hit[0] if hit else None
        elif row is None and key is None:
            n["row"] = above
        if not good:
            warn("note-unresolved", line, n["text"][:40])


def resolve_keys(doc, warn):
    by_name = {t.name: t for t in doc.tables if t.name is not None}

    def declared(t):
        return {a["name"] for a in t.columns.values() if "name" in a}

    for t in doc.tables:
        if t.primary_key is not None and not set(t.primary_key) <= declared(t):
            warn("primary-key-unresolved", t.line, ",".join(t.primary_key))
            t.primary_key = None
    for t in doc.tables:
        for line, col, v, label in t.label_lines:
            if col not in declared(t):
                warn("columns-unresolved", line, col)
                continue
            if v in t.labels.get(col, {}):
                warn("key-duplicate", line)
            t.labels.setdefault(col, {})[v] = label
        sets = []
        for kw, line, cols in t.sets:
            if cols is None or not set(cols) <= declared(t):
                warn("columns-unresolved", line, ",".join(cols or []))
            else:
                sets.append((kw, line, cols))
        t.sets = sets
        t.set_lines = {tuple(cols): line for _, line, cols in sets}
        t.unique, t.index = ([c for kw, _, c in sets if kw == k] for k in ("unique", "index"))
        fks = []
        for a in t.columns.values():
            if "references" in a and "name" not in a:
                warn("references-unresolved", a.line, a["references"])
            elif "references" in a:
                tn, _, cols = a["references"].partition(".")
                fks.append(([a["name"]], tn, cols.split(",") if cols else None, {}, a.line))
        for line, fk in t.fk_lines:
            if fk["columns"] is None or fk["references"] is None:
                warn("references-unresolved", line)
                continue
            tn, _, cols = fk["references"].partition(".")
            fks.append((fk["columns"], tn, cols.split(",") if cols else None, {k: fk[k.replace("_", "-")] for k in ("on_delete", "on_update") if fk[k.replace("_", "-")]}, line))
        for cols, tn, target, actions, line in fks:
            tt = by_name.get(tn)
            if tt is not None and target is None:
                target = tt.primary_key
            if (tt is None or target is None or len(target) != len(cols)
                    or not set(cols) <= declared(t) or not set(target) <= declared(tt)):
                warn("references-unresolved", line, tn)
                continue
            t.foreign_keys.append({"columns": cols, "table": tn, "target": target, **actions})


def check_primary_keys(doc):
    for t in doc.tables:
        if t.primary_key is None or not t.read:
            continue
        pos = [t.bindings.get(c) for c in t.primary_key]
        if None in pos:
            continue
        seen = set()
        for r in t.records:
            key = tuple(r[p] for p in pos)
            if None in key or key in seen:
                doc.report("primary-key-violation", t.line, f"{t.label}, " + (f"{','.join(map(str, key))} is there twice" if None not in key else "a null"))
                break
            seen.add(key)


def name_of(a):
    return a.get("name") or f"column {a.get('index')}"


def check_values(doc):
    """constraint-violation and type-mismatch of a validator."""
    for t in doc.tables:
        at = {id(a): p for p, a in t.by_pos.items() if t.width is None or p < t.width}
        for a in t.columns.values():
            pos = at.get(id(a))
            vals = [r[pos] for r in t.records] if t.read and pos is not None else []
            some = [v for v in vals if v is not None]
            if a.get("required") == "1" and None in vals:
                doc.report("constraint-violation", a.line, f"required, {name_of(a)}")
            if a.get("unique") == "1" and len(set(some)) != len(some):
                doc.report("constraint-violation", a.line, f"unique, {name_of(a)}")
            typ = type_of(a)
            if "enum" in a:
                parts = some
                if typ and typ[2]:
                    parts = [x if isinstance(x, str) else json.dumps(x) for v in some for x in elements(v) or [] if x is not None]
                other = [x for x in parts if x not in a["enum"].split("|")]
                if other:
                    doc.report("constraint-violation", a.line, f"enum, {name_of(a)} has {other[0]!r}")
            default = [unescape(a["default"]) if a.get("escape") == "backslash" else a["default"]] if "default" in a else []
            wrong = next((v for v in some + default if not value_fits(a, v)), None)
            if wrong is not None:
                doc.report("type-mismatch", a.line, f"{name_of(a)} {a.get('type')} has {wrong!r}")
        for cols in t.unique if t.read else ():
            pos = [t.bindings.get(c) for c in cols]
            if None in pos or any(p >= (t.width or 0) for p in pos):
                continue
            keys = [k for r in t.records if None not in (k := tuple(r[p] for p in pos))]
            if len(set(keys)) != len(keys):
                doc.report("constraint-violation", t.set_lines.get(tuple(cols), t.line), f"unique {','.join(cols)}")
