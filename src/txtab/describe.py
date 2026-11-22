"""Plain CSV/TSV -> a .txtab that describes it: inferred types, aggregates, the data inline."""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal

from .text import Unterminated, split_record

DELIM_NAMES = {",": "comma", "\t": "tab", ";": "semicolon", "|": "pipe"}
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
INT = re.compile(r"-?\d+\Z")
DEC = re.compile(r"-?\d+\.\d+\Z")
FLOAT = re.compile(r"-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)\Z")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
DATETIME = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?\Z")
BOOL = re.compile(r"(?:true|false)\Z", re.I)


def _guess_delimiter(lines: list[str]) -> str:
    best, best_score = ",", -1
    for d in DELIM_NAMES:
        counts = []
        for line in lines[:20]:
            r = split_record(line, d, '"')
            counts.append(0 if isinstance(r, Unterminated) else len(r))
        first = counts[0] if counts else 0
        if first < 2:
            continue
        score = sum(1 for c in counts if c == first) * 100 + first
        if score > best_score:
            best, best_score = d, score
    return best


def infer_type(values: list[str]) -> str:
    vs = [v for v in values if v != ""]
    if not vs:
        return "string"
    if all(INT.match(v) for v in vs):
        return "int" if all(abs(int(v)) <= 2147483647 for v in vs) else "long"
    if all(INT.match(v) or DEC.match(v) for v in vs):
        return "decimal"
    if all(INT.match(v) or DEC.match(v) or FLOAT.match(v) for v in vs):
        return "double"
    if all(BOOL.match(v) for v in vs):
        return "boolean"
    if all(DATE.match(v) for v in vs):
        return "date"
    if all(DATETIME.match(v) for v in vs):
        return "datetime"
    return "string"


def _column_name(header: str, k: int, used: set[str]) -> str:
    n = unicodedata.normalize("NFKD", header).encode("ascii", "ignore").decode()
    n = re.sub(r"[^A-Za-z0-9_]+", "_", n).strip("_").lower()
    if not n or not re.match(r"[A-Za-z_]", n):
        n = f"col_{n or k}"
    out, i = n, 2
    while out in used:
        out, i = f"{n}_{i}", i + 1
    used.add(out)
    return out


def _quote_if_needed(v: str, delim: str) -> str:
    return '"' + v.replace('"', '""') + '"' if (delim in v or '"' in v or v != v.strip()) else v


def _kv_value(v: str) -> str:
    return '"' + v.replace('"', '""') + '"' if (re.search(r'[\s"]', v) or v == "") else v


def describe_csv(text: str, file_name: str) -> str:
    """Describes a CSV text as Text Tables. Raises ValueError when it cannot (multi-line values, ragged rows)."""
    lines = [x[:-1] if x.endswith("\r") else x for x in text.lstrip("﻿").split("\n")]
    while lines and lines[-1] == "":
        lines.pop()
    if not lines:
        raise ValueError("the file is empty")
    delim = _guess_delimiter(lines)
    rows = []
    for i, line in enumerate(lines):
        r = split_record(line, delim, '"')
        if isinstance(r, Unterminated):
            raise ValueError(f"line {i + 1}: a quoted value continues on the next line; Text Tables records are "
                             f"single-line")
        rows.append(r)
    header = rows.pop(0)
    width = len(header)
    for i, r in enumerate(rows):
        if len(r) != width:
            raise ValueError(f"line {i + 2} has {len(r)} fields, the header has {width}")

    used: set[str] = set()
    cols = []
    for k, h in enumerate(header):
        values = [r[k] for r in rows]
        name = _column_name(h, k, used)
        cols.append({"name": name, "title": h if h != name else None, "type": infer_type(values), "values": values})

    needs_quote = any(delim in v or '"' in v for r in [header] + rows for v in r)
    all_lines = [delim.join(r) for r in [header] + rows]
    prefix = next((p for p in ("#", "##", "%%", "//", ";;")
                   if delim not in p and not any(x == p or x.startswith(p + " ") for x in all_lines)), "#")
    table = re.sub(r"[^A-Za-z0-9_]+", "_", re.sub(r"\.[^.]+$", "", file_name)).strip("_") or "data"
    if table[0].isdigit():
        table = "_" + table
    P = prefix
    out = [f"{P} texttables=0.1 delim={DELIM_NAMES[delim]}{' quote=double' if needs_quote else ''}",
           f"{P} meta-source {file_name}",
           f"{P} meta-tool txtab-python",
           f"{P} table name={table if NAME.match(table) else 'data'} rows={len(rows)} columns={width}"]
    for c in cols:
        title = f" title={_kv_value(c['title'])}" if c["title"] is not None else ""
        out.append(f"{P} column name={c['name']}{title} type={c['type']}")

    def agg(name, f):
        vals = [f(c) for c in cols]
        if any(v != "" for v in vals):
            out.append(f"{P} agg-{name} " + delim.join(_quote_if_needed(v, delim) for v in vals))

    def nonnull(c):
        return [v for v in c["values"] if v != ""]

    exact = {"int", "long", "decimal"}
    numeric = exact | {"double"}
    agg("count-nonnull", lambda c: str(len(nonnull(c))))
    agg("count-null", lambda c: str(len(c["values"]) - len(nonnull(c))))
    agg("count-distinct", lambda c: str(len(set(nonnull(c)))))
    agg("sum", lambda c: str(sum((Decimal(v) for v in nonnull(c)), Decimal(0))) if c["type"] in exact and nonnull(c)
        else "")
    agg("min", lambda c: min(nonnull(c), key=float) if c["type"] in numeric and nonnull(c) else "")
    agg("max", lambda c: max(nonnull(c), key=float) if c["type"] in numeric and nonnull(c) else "")
    agg("len-min", lambda c: str(min(len(v) for v in nonnull(c))) if c["type"] == "string" and nonnull(c) else "")
    agg("len-max", lambda c: str(max(len(v) for v in nonnull(c))) if c["type"] == "string" and nonnull(c) else "")
    for r in [header] + rows:
        out.append(delim.join(_quote_if_needed(v, delim) if needs_quote else v for v in r))
    return "\n".join(out) + "\n"
