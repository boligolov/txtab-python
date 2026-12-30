"""Writing a new .txtab in the native form: `;`, quotes only where needed, nulls as empty fields.

A table's rows are read twice, first to see what the data needs (a null marker, escapes, another type), then to write it,
so a table of any size takes no memory.
"""

from __future__ import annotations

import os
import re
import tempfile
import zipfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import IO, Any, Optional, Union

from .archive import make_comment
from .errors import CORE, EXTENSIONS
from .parse import CUSTOM, NATIVE, SQL_TYPE, fits, key_def, type_of, value_fits


class WriteError(ValueError):
    """A value that cannot be written."""


def token(key: str, value: str) -> str:
    """key=value of a system line."""
    if "\n" in value or "\r" in value:
        raise WriteError(f"{key}: a line break in {value[:40]!r}")
    return f'{key}="{value.replace(chr(34), chr(34) * 2)}"' if value == "" or " " in value or value[0] == '"' else f"{key}={value}"


def kv(attrs: dict[str, Any]) -> str:
    """Tokens of a system line. True is 1; None and False are left out; a list repeats the key."""
    return " ".join(token(k, "1" if x is True else str(x)) for k, v in attrs.items() for x in (v if isinstance(v, list) else [v]) if x is not None and x is not False)


def escape(v: str) -> str:
    return v.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")


def csv_field(v: str, alone: bool = False, delim: str = ";", quote: Optional[str] = '"') -> str:
    """A field by the core's rules for writers. `alone`: the only one of its record."""
    if "\n" in v or "\r" in v:
        raise WriteError(f"a line break in {v[:40]!r}: the column needs escape=backslash")
    if not (delim in v or "#" in v or v != v.strip() or (quote and v.startswith(quote)) or (alone and not v)):
        return v
    if quote is None:
        if delim in v or (alone and not v) or v.lstrip(" \t").startswith("#"):
            raise WriteError(f"{v[:40]!r} needs quotes, and the table has quote=none")
        return v
    return quoted(v, quote)


def quoted(v: str, quote: str = '"') -> str:
    return quote + v.replace(quote, quote * 2) + quote


@dataclass
class NewTable:
    name: str
    columns: list[dict[str, Any]]
    """Attributes of the column lines; keys that are no attributes are the caller's own. The default is written as it is meant: escaping is done here."""
    rows: Union[Sequence[Sequence[Optional[str]]], Callable[[], Iterable[Sequence[Optional[str]]]]]
    """The records; None is null. For data that does not fit in memory, a function: it gives the records from the start each
    time, and has to give the same ones."""
    attrs: dict[str, Any] = field(default_factory=dict)
    """Of the table line, without name= and rows=."""
    lines: list[str] = field(default_factory=list)
    """System lines after the columns, without the '# '."""
    downgrade: Optional[Callable[[int, str], None]] = None
    """Called with a column and a value that does not fit its type; changes the column, and rows() too if it needs to."""


def records(t: NewTable) -> Iterable[Sequence[Optional[str]]]:
    return t.rows() if callable(t.rows) else t.rows


def look(t: NewTable) -> tuple[int, list[tuple[str, bool]]]:
    """-> number of records, and per column its null marker and whether it is escaped. Changes column attributes."""
    while True:
        n, count = len(t.columns), 0
        nulls, empty, breaks, markers = [False] * n, [False] * n, [False] * n, [set() for _ in range(n)]
        typed = [type_of(c) is not None and c.get("type") != "string" for c in t.columns]
        seen = [{**c, "unsigned": "1" if c.get("unsigned") else "0"} for c in t.columns]   # as a reader sees them
        again = False
        for r in records(t):
            count += 1
            for i, v in enumerate(r):
                if v is None:
                    nulls[i] = True
                    continue
                if v == "":
                    empty[i] = True
                elif "\n" in v or "\r" in v:
                    breaks[i] = True
                if "\0" in v:
                    raise WriteError(f"{t.name}.{t.columns[i]['name']}: a value with U+0000, which no text file can hold")
                if v.startswith("\\N"):
                    markers[i].add(v)
                if typed[i] and not value_fits(seen[i], v):
                    if t.downgrade is None:
                        raise WriteError(f"{t.name}.{t.columns[i]['name']}: {v[:40]!r} is not a {t.columns[i]['type']}")
                    t.downgrade(i, v)
                    again = True
                    break
            if again:
                break
        if again:
            continue
        plan = []
        for i, c in enumerate(t.columns):
            typ, null = type_of(c), ""
            text = typ is None or (not typ[2] and bool(CORE["types"][typ[0]].get("empty")))
            c.pop("null", None)   # a marker without nulls would only be in the way
            if text and nulls[i]:
                if empty[i]:
                    null = "\\N"
                    while null in markers[i]:
                        null += "N"
                c["null"] = null
            esc = breaks[i] or c.get("escape") == "backslash" or any(x in (c.get("default") or "") for x in "\n\r")
            if esc:
                c["escape"] = "backslash"
                if c.get("default") is not None:
                    c["default"] = escape(c["default"])
            plan.append((null, esc))
        return count, plan


ORDER = ["name", "title", "sql-name", "type", "unsigned", "required", "unique", "null", "escape", "enum", "default", "default-by", "identity", SQL_TYPE, "unit", "description"]
OTHERS = {*CORE["lines"]["column"]["keys"], *(k for x in EXTENSIONS.values() for k in x.get("column", {}))} - set(ORDER)
"""Attributes that follow in the order they are given."""
OWN = {"name", "rows", "header", "delim", "quote", "null", "reference", "encoding", "storage"}
"""Keys that say how the data is written, which is up to the writer."""


def write_tables(out: IO[str], tables: Iterable[NewTable], lines: Iterable[str] = ()) -> dict[str, int]:
    """Writes a file; `lines` are system lines of the file block, without the '# '. -> records per table"""
    counts = {}
    out.write("# texttables=1\n")
    for s in lines:
        out.write(system(s))
    for t in tables:
        if own := OWN & t.attrs.keys():
            raise WriteError(f"{t.name}: {', '.join(sorted(own))}: up to the writer")
        counts[t.name], plan = look(t)
        out.write("# table " + kv({"name": t.name, "rows": counts[t.name], **t.attrs}) + "\n")
        for c in t.columns:
            own = [k for k in c if k.startswith(SQL_TYPE) and key_def("column", k)]
            keys = [x for k in ORDER for x in (own if k == SQL_TYPE else [k])]
            out.write("# column " + kv({k: c.get(k) for k in [*keys, *(k for k in c if k in OTHERS or k.startswith(CUSTOM))]}) + "\n")
        for s in t.lines:
            out.write(system(s))
        alone = len(t.columns) == 1
        header = [c.get("title", c["name"]) for c in t.columns]
        out.write((quoted(header[0]) if alone and any(x in header[0] for x in NATIVE["delim_suspects"]) else ";".join(csv_field(h, alone) for h in header)) + "\n")
        written = 0
        for r in records(t):
            written += 1
            out.write(";".join([csv_field(null if v is None else escape(v) if esc else v, alone) for v, (null, esc) in zip(r, plan)]) + "\n")
        if written != counts[t.name]:
            raise WriteError(f"{t.name}: the data changed while it was read")
    return counts


def system(s: str) -> str:
    if "\n" in s or "\r" in s:
        raise WriteError(f"a line break in a system line: {s[:40]!r}")
    return f"# {s}\n"


def write_file(path: str, tables: Iterable[NewTable], lines: Iterable[str] = ()) -> dict[str, int]:
    """Writes a .txtab, or a .txtab.zip. The file appears when it is complete: a failure leaves what was there."""
    folder, name = os.path.split(os.path.abspath(path))
    zipped = name.lower().endswith(".zip")
    main = name[:-4] if zipped else name
    if not main.lower().endswith(".txtab"):
        raise WriteError(f"{name}: the name has to end with .txtab or .txtab.zip")
    with tempfile.TemporaryDirectory(dir=folder, prefix=".txtab-") as tmp:
        body = os.path.join(tmp, "main")
        with open(body, "w", encoding="utf-8", newline="\n") as f:
            counts = write_tables(f, tables, lines)
        if zipped:
            packed = os.path.join(tmp, "zip")
            with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as z:
                z.write(body, main)
                with open(body, "rb") as f:
                    z.comment = make_comment(f.read())
            body = packed
        os.replace(body, path)
    return counts


def identifier(name: str, used: set[str]) -> str:
    """A valid name for a column or a table called `name`, not one of `used`; adds it there."""
    import unicodedata
    n = name
    if not fits("identifier", n):
        n = re.sub(r"[^A-Za-z0-9_]+", "_", unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()).strip("_")
        if not n or n[0].isdigit():
            n = f"column_{n or len(used)}"
    out, i = n, 2
    while out in used:
        out, i = f"{n}_{i}", i + 1
    used.add(out)
    return out
