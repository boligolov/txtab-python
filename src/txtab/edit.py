"""Changing a file and keeping everything else in it: comments, notes, unknown lines, the way values are written.

>>> e = Editor(open("orders.txtab", "rb").read())
>>> t = e.table("orders")
>>> t.rows.sort(key=lambda r: r["amount"])
>>> t.rows[0]["amount"] = "5.00"
>>> t.set_column("amount", unit="USD")
>>> open("orders.txtab", "wb").write(e.bytes())

`rows` is an ordinary list. A comment between the records moves with the record above it, and goes only with it; a note
or a link goes with the record it is about. What the file claims about its data (rows=, aggregates, order=, sizes) is
corrected or dropped. A file that is not changed comes out byte for byte the same.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Optional

from .extensions import link_line
from .parse import Doc, Table, note_of
from .reader import parse
from .write import csv_field, escape, token

CLAIMS = {"agg-mismatch", "order-mismatch", "max-value-length-mismatch"}
TOKEN = re.compile(r' *([^ =]+)=("(?:[^"]|"")*"|[^ ]*)')


def with_keys(line: str, changes: dict[str, Any]) -> str:
    """A system line with key=value tokens changed in place, added at the end, or taken out (None or False)."""
    m = re.match(r"# [^ ]+", line)
    head, rest, out, left = m[0], line[m.end():], [], dict(changes)
    for x in TOKEN.finditer(rest):
        if x[1] not in changes:
            out.append(x[0].strip(" "))
        elif x[1] in left:
            out += _tokens(x[1], left.pop(x[1]))
    for k, v in left.items():
        out += _tokens(k, v)
    return " ".join([head, *out])


def _tokens(k: str, v: Any) -> list[str]:
    return [token(k, "1" if x is True else str(x)) for x in (v if isinstance(v, list) else [v]) if x is not None and x is not False]


def raw_fields(line: str, delim: str, quote: Optional[str]) -> list[str]:
    """The fields of a record with their quotes."""
    out, i = [], 0
    while True:
        end = i
        if quote is not None and line.startswith(quote, i):
            end = i + 1
            while True:
                end = line.index(quote, end) + 1
                if not line.startswith(quote, end):
                    break
                end += 1
        end = line.find(delim, end)
        if end < 0:
            return [*out, line[i:]]
        out.append(line[i:end])
        i = end + 1


class Row:
    """A record. Read and change its values by column name, or by position; None is null."""

    def __init__(self, table: "EditTable", values: list, raw: Optional[str], lines: list[str], index: Optional[int]):
        self.table, self.values, self.raw, self.lines, self.index = table, values, raw, lines, index
        self.was = list(values)

    def _at(self, c) -> int:
        if isinstance(c, int):
            return c
        p = self.table.position(c)
        if p is None:
            raise KeyError(c)
        return p

    def __getitem__(self, c) -> Optional[str]:
        return self.values[self._at(c)]

    def __setitem__(self, c, v: Optional[str]) -> None:
        self.values[self._at(c)] = v


class EditTable:
    def __init__(self, t: Table):
        self.read = t
        """The table as the reader sees it."""
        self.head: list[str] = []
        """The system lines and comments above the data."""
        self.top: list[str] = []
        """The header row and what stands between it and the first record."""
        self.rows: list[Row] = []

    def position(self, c: str) -> Optional[int]:
        p = self.read.bindings.get(c)
        return self.read.header_cells.index(c) if p is None and c in (self.read.header_cells or []) else p

    def add(self, values: dict[str, Optional[str]], at: Optional[int] = None) -> Row:
        """A new record; columns that are not given are null."""
        if self.read.reference is not None:
            raise ValueError(f"the data of {self.read.label} is in {self.read.reference}")
        if self.read.width is None:
            raise ValueError(f"{self.read.label} has no header row")
        r = Row(self, [None] * self.read.width, None, [], None)
        for c, v in values.items():
            r[c] = v
        self.rows.insert(len(self.rows) if at is None else at, r)
        return r

    def set(self, **keys: Any) -> None:
        """Changes keys of the # table line; primary_key stands for primary-key, None takes a key out."""
        i = next((i for i, s in enumerate(self.head) if s.startswith("# table ")), None)
        if i is None:
            raise ValueError("the file has no # table line")
        self.head[i] = with_keys(self.head[i], {k.replace("_", "-"): v for k, v in keys.items()})

    def set_column(self, name: str, **keys: Any) -> None:
        """Changes the # column line of a column, or adds one."""
        changes = {k.replace("_", "-"): v for k, v in keys.items()}
        at = [i for i, s in enumerate(self.head) if s.startswith("# column ")]
        for i in at:
            if dict((m[1], m[2].strip('"')) for m in TOKEN.finditer(self.head[i][8:])).get("name") == name:
                self.head[i] = with_keys(self.head[i], changes)
                return
        where = at[-1] + 1 if at else next((i + 1 for i, s in enumerate(self.head) if s.startswith(("# table ", "# texttables="))), len(self.head))
        self.head.insert(where, with_keys("# column", {"name": name, **changes}))

    def record(self, r: Row) -> str:
        """The line of a record: as it was when no value changed."""
        if len(r.values) != self.read.width:
            raise ValueError(f"{len(r.values)} values instead of {self.read.width}")
        if r.raw is not None and r.values == r.was:
            return r.raw
        was, d, q = raw_fields(r.raw, self.read.d, self.read.q) if r.raw is not None else None, self.read.d, self.read.q
        return d.join(was[i] if was and v == r.was[i] else csv_field(self.field(i, v), len(r.values) == 1, d, q) for i, v in enumerate(r.values))

    def field(self, i: int, v: Optional[str]) -> str:
        read = self.read.readers[i] if self.read.readers else (lambda x: x)
        a = self.read.by_pos.get(i, {})
        if v is None:
            for marker in ["", *a.get("null", []), *sorted(self.read.markers)]:
                if read(marker) is None:
                    return marker
            raise ValueError(f"{self.read.label}, column {a.get('name', i)}: no marker for a null; set null= first")
        s = escape(v) if a.get("escape") == "backslash" else v
        if read(s) != v:
            raise ValueError(f"{self.read.label}, column {a.get('name', i)}: {v[:40]!r} would be read as a null")
        return s


class Editor:
    def __init__(self, data: bytes, base_dir: Optional[str] = None):
        self.doc: Doc = parse(data, base_dir)
        if not self.doc.ok:
            raise ValueError(str(self.doc.error or "not a Text Tables file"))
        self.data, self.base_dir = data, base_dir
        self.bom = data.startswith(b"\xef\xbb\xbf")
        text = data.decode("utf-8-sig")
        first = text.partition("\n")[0]
        self.newline = "\r\n" if first.endswith("\r") else "\n"
        self.last_break = text.endswith("\n")
        lines = [x[:-1] if x.endswith("\r") else x for x in (text[:-1] if self.last_break else text).split("\n")]
        self.head: list[str] = []
        """The lines of the file block."""
        self.tables = [EditTable(t) for t in self.doc.tables]
        self._split(lines)
        self.old = [list(t.rows) for t in self.tables]
        self.before = self._state()
        self.heads = self._heads()

    def table(self, name: Optional[str] = None) -> EditTable:
        """The table of this name; without a name, the only one."""
        found = [t for t in self.tables if name is None or t.read.name == name]
        if len(found) != 1:
            raise KeyError(name)
        return found[0]

    def _split(self, lines: list[str]) -> None:
        k, t, block, seen = -1, None, self.head, 0
        for s in lines:
            system = s == "#" or s.startswith("# ")
            if s.startswith("# table ") or s == "# table":
                # comments right above the line belong to it
                own = []
                while block and not seen and (block[-1] == "#" or block[-1].startswith("# --")):
                    own.insert(0, block.pop())
                k += 1
                t, seen = self.tables[k], 0
                block = t.head
                block += [*own, s]
                continue
            if system or (s == "" and not seen):
                block.append(s)
                continue
            if t is None:   # the first record of a file without # table lines
                t = self.tables[0]
                t.head, self.head = self.head, []
                block = t.head
            if t.read.header == 1 and not seen:
                t.top.append(s)
                block = t.top
            else:
                i = len(t.rows)
                t.rows.append(Row(t, list(t.read.records[i]), s, [], i))
                block = t.rows[-1].lines
            seen += 1

    def _heads(self):
        return [list(self.head)] + [[*t.head, None, *t.top, *(x for r in t.rows for x in r.lines)] for t in self.tables]

    def _state(self):
        return [[(id(r), tuple(r.values)) for r in t.rows] for t in self.tables]

    def bytes(self) -> bytes:
        """The file with the changes. Raises ValueError when they do not make a readable file."""
        for t in self.tables:
            if not (t.read.reference is None or not t.rows):
                raise ValueError(f"the data of {t.read.label} is in {t.read.reference}")
        if self._state() == self.before and self._heads() == self.heads:
            return self.data   # also when its lines end in different ways
        out = self._text(set())
        if re.sub(rb"\r(?=\n|\Z)", b"", out) == re.sub(rb"\r(?=\n|\Z)", b"", self.data):
            return self.data   # two equal records changed places
        doc = parse(out, self.base_dir)
        drop = {(d.line, d.code) for d in doc.diagnostics if d.code in CLAIMS} if self._state() != self.before else set()
        if drop and doc.ok:
            out = self._text(drop)
            doc = parse(out, self.base_dir)
        if not doc.ok:
            raise ValueError(str(doc.error))
        return out

    def _text(self, drop: set[tuple[int, str]]) -> bytes:
        now, out = self._state(), list(self.head)
        for t, was, is_ in zip(self.tables, self.before, now):
            out += t.head + t.top + [x for r in t.rows for x in (t.record(r), *r.lines)] if was == is_ else self._changed(t, was, is_)
        for line, code in sorted(drop, reverse=True):
            i = line - 1
            if code == "agg-mismatch":
                del out[i]
            else:
                out[i] = with_keys(out[i], {"order": None} if code == "order-mismatch" else {"max-value-length": None})
        return (b"\xef\xbb\xbf" if self.bom else b"") + (self.newline.join(out) + (self.newline if self.last_break else "")).encode("utf-8")

    def _changed(self, t: EditTable, was: list, is_: list) -> list[str]:
        """The lines of a table whose records are others now, or in another order."""
        same_records = Counter(v for _, v in was) == Counter(v for _, v in is_)
        at = {r.index: i for i, r in enumerate(t.rows) if r.index is not None}   # old index -> new
        pk = [t.read.bindings.get(c) for c in t.read.primary_key or []]
        keys = {} if None in pk or not pk else {tuple(r[p] for p in pk): i for i, r in reversed(list(enumerate(t.read.records)))}
        new_keys = {tuple(r.values[p] for p in pk): i for i, r in enumerate(t.rows)} if keys else {}

        def target(address: dict) -> Any:
            """Old index of the record a line is about; None: it has no address of a record, or it leads nowhere."""
            if address.get("row") is not None and re.fullmatch("[0-9]+", address["row"]):
                return int(address["row"]) if int(address["row"]) < len(t.read.records) else None
            return keys.get(tuple(address["key"])) if address.get("key") else None

        def moved(s: str, kw: str) -> Optional[str]:
            """The line with its address corrected; None when its record is gone."""
            payload = s[len(kw) + 3:]
            a = (note_of if kw == "note" else link_line)(payload)[0]
            old = target(a)
            if old is None:
                return s
            if a.get("row") is not None:
                return re.sub(r"(^| )row=[0-9]+", rf"\g<1>row={at[old]}", s, count=1) if old in at else None
            if tuple(a["key"]) in new_keys:
                return s
            if old not in at:
                return None
            r = t.rows[at[old]]   # its key was changed
            if any(r.values[p] is None for p in pk):
                raise ValueError(f"{t.read.label}: a null in the primary key")
            n = iter(r.values[p] for p in pk)
            return re.sub(r'(?<= )key=("(?:[^"]|"")*"|[^ ]*)', lambda _: token("key", next(n)), s, count=len(pk))

        def attached(lines: list[str]) -> list[str]:
            out = []
            for s in lines:
                if s.startswith(("# page ", "# header ")) or s == "# page":
                    continue   # pages count the records
                if s.startswith("# note "):
                    s = moved(s, "note")
                    if s is None:
                        continue
                out.append(s)
            return out

        head = []
        for s in t.head:
            if s.startswith("# table ") and t.read.rows is not None:
                s = with_keys(s, {"rows": len(t.rows)})
            elif s.startswith("# agg-") and not same_records:
                s = None
            elif s.startswith(("# note ", "# link ")):
                s = moved(s, s[2:6])
            if s is None:
                while head and (head[-1] == "#" or head[-1].startswith("# --")):   # a comment goes with its line
                    head.pop()
                continue
            head.append(s)
        out = head + attached(t.top)
        kept = {id(r) for r in t.rows}
        orphans: dict[int, list[str]] = {}
        for r in self.old[self.tables.index(t)]:
            if id(r) in kept:
                continue
            for s in r.lines:   # a note under a record that is gone, but about another one
                if s.startswith("# note ") and (old := target(note_of(s[7:])[0])) is not None and old in at:
                    orphans.setdefault(at[old], []).append(s)
        for i, r in enumerate(t.rows):
            out += [t.record(r), *attached(r.lines), *attached(orphans.get(i, []))]
        return out
