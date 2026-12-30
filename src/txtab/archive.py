"""The archive extension: .txtab.zip, its comment, and tables stored by column."""

from __future__ import annotations

import io
import os
import pathlib
import posixpath
import re
import zipfile
import zlib
from typing import Callable, Optional

from .errors import Fail
from .extensions import fits_ext

LIMIT = 1 << 32
"""Bytes an archive may unpack to; more is taken for a trap."""


class Archive:
    """An opened .txtab.zip: `main`, the bytes of the main file, and `files`, the entries by name (None: cannot be opened)."""

    def __init__(self, data: bytes, limit: int = LIMIT):
        try:
            self.zip = zipfile.ZipFile(io.BytesIO(data))
            self.main_name = self.zip.infolist()[0].filename
            if not fits_ext("archive", "main-file", self.main_name):
                raise Fail("archive-unreadable", 0, f"the first entry is {self.main_name}")
            self.left = limit
            self.main = self._read(self.zip.infolist()[0])
        except UNREADABLE as e:
            raise Fail("archive-unreadable", 0, str(e)) from None
        self.comment = self.zip.comment
        self.files = Entries(self)

    def _read(self, info: zipfile.ZipInfo) -> bytes:
        with self.zip.open(info) as f:
            data = f.read(self.left + 1)   # counts what is really unpacked
        if len(data) > self.left:
            raise zipfile.BadZipFile("more data than the limit")
        self.left -= len(data)
        return data


class Entries(dict):
    """Entries by name, unpacked when they are asked for."""

    def __init__(self, archive: Archive):
        super().__init__()
        self.archive = archive
        self.info = {}
        for i in archive.zip.infolist():
            if not i.is_dir():
                self.info.setdefault(i.filename, i)

    def get(self, name, default=None):
        if name not in self.info:
            return default
        if name not in self:
            try:
                self[name] = self.archive._read(self.info[name])
            except UNREADABLE:
                self[name] = None
        return self[name]

    def names(self) -> list[str]:
        return list(self.info)


UNREADABLE = (zipfile.BadZipFile, NotImplementedError, RuntimeError, IndexError, zlib.error, EOFError)
FLAG = "# meta-comment-truncated"
LEVELS = [["meta-"], ["column"], ["value", "foreign-key", "unique", "index"], ["agg-"], ["sql-pre-data", "sql-post-data"], ["sql-dql"], [""]]


def description(main: bytes) -> list[str]:
    """Lines of the main file that belong in the ZIP comment."""
    lines = [s.removesuffix("\r") for s in main.decode("utf-8-sig").split("\n")]
    out, data = lines[:1], False
    for s in lines[1:]:
        if s.startswith("# table ") or s == "# table":
            data = False
        elif s == "" or s.strip(" ") == "#" or s == "# --" or s.startswith("# -- "):
            continue
        elif not s.startswith("# ") or s.startswith("# page "):
            data = True
        if not data:
            out.append(s)
    return out


def is_table(s):
    return s == "# table" or s.startswith("# table ")


def level(s):
    kw = s[2:].split(" ")[0]
    return next(i for i, names in enumerate(LEVELS) if any(kw == n or n[-1:] in ("-", "") and kw.startswith(n) for n in names))


def make_comment(main: bytes, limit: int = 65535) -> bytes:
    """The ZIP comment a writer puts into the archive; empty when it does not fit at all."""
    lines = description(main)
    text = lambda some: "".join(s + "\n" for s in some).encode("utf-8")
    if len(text(lines)) <= limit:
        return text(lines)
    best = b""
    for n in range(len(LEVELS)):
        got = text([lines[0], FLAG] + [s for s in lines[1:] if is_table(s) or level(s) < n])
        if len(got) > limit:
            break
        best = got
    return best


def comment_fits(comment: bytes, main: bytes) -> bool:
    try:
        got = [s.removesuffix("\r") for s in comment.decode("utf-8").removesuffix("\n").split("\n")]
    except UnicodeDecodeError:
        return False
    want = description(main)
    if got[1:2] != [FLAG]:
        return got == want
    del got[1]
    rest = iter(want)
    return got[0] == want[0] and all(s in rest for s in got) and list(filter(is_table, got)) == list(filter(is_table, want))


def storage(base_dir: Optional[str], files: Optional[Entries]) -> tuple[Callable, Callable]:
    """The functions reader.py calls for reference=: open a file, and read a table of column files."""
    norm = lambda ref: posixpath.normpath(ref)

    def open_file(ref):
        if files is not None:
            return None if ref.endswith("/") else files.get(norm(ref))
        path = None if base_dir is None else os.path.normpath(os.path.join(base_dir, *ref.split("/")))
        return open(path, "rb").read() if path and os.path.isfile(path) else None

    def listing(ref):
        """{path below the directory: bytes, None when it cannot be opened}"""
        d = norm(ref) + "/"
        if files is not None:
            d = "" if d == "./" else d
            return {n[len(d):]: files.get(n) for n in files.names() if n.startswith(d)}
        root = pathlib.Path(base_dir or "/nowhere", *ref.split("/"))
        return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}

    def columns(t, warn, decode):
        if stored(t.keys)[0] != "columns":
            return None
        size, found = stored(t.keys)[1], {}
        for n, b in listing(t.reference).items():
            parts = n.split("/")
            if size is None and len(parts) == 1 and fits_ext("archive", "column-file", n):
                found.setdefault(n, []).append((0, b))
            elif size and len(parts) == 2 and fits_ext("archive", "column-file", parts[0] + ".col") and fits_ext("archive", "section-file", parts[1]):
                found.setdefault(parts[0] + ".col", []).append((int(parts[1][:-4]), b))
        t.by_name, t.read = True, False
        if not found or any(b is None for v in found.values() for _, b in v):
            warn("reference-not-found", t.line, t.reference)
            return []
        names, cols = {}, []
        for n in sorted(found, key=lambda n: int(re.match("[0-9]+", n)[0])):
            i, _, name = n[:-4].partition("-")
            names.setdefault(int(i), name)
            values = []
            for k, (start, b) in enumerate(sorted(found[n], key=lambda x: x[0])):
                body = decode(t, b)
                if body is None:
                    warn("encoding-unsupported", t.line, t.encoding or "")
                    return []
                part = [s.removesuffix("\r") for s in body.split("\n")]
                if part[-1] == "":
                    part.pop()
                if size and (start != k * size or len(values) != start or len(part) > size):
                    names[-1] = ""  # not cut as section-size= says
                values += part
            cols.append(values)
        if sorted(names) != list(range(len(cols))) or len({len(c) for c in cols}) != 1:
            warn("storage-mismatch", t.line, t.reference)
            return []
        t.read = True
        return ([list(names.values())] if t.header else []) + [list(r) for r in zip(*cols)]
    return open_file, columns


def stored(keys):
    """storage and section-size that count, and how many of the two are wrong."""
    s, n, bad = keys.get("storage", "rows"), keys.get("section-size"), 0
    if not fits_ext("archive", "storage", s) or s == "columns" and not keys.get("reference", "").endswith("/"):
        s, bad = "rows", 1
    if n is not None and (s != "columns" or not fits_ext("archive", "section-size", n)):
        n, bad = None, bad + 1
    return s, n and int(n), bad
