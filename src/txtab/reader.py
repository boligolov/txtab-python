"""parse() and load(): a file with all its extensions."""

from __future__ import annotations

import os
from collections.abc import Iterable
from typing import Optional, Union

from . import archive as _archive
from . import extensions as _extensions
from .errors import EXTENSIONS, Diagnostic, Fail
from .parse import Doc, parse_core

ALL = tuple(EXTENSIONS)


def parse(data: bytes, base_dir: Optional[str] = None, extensions: Iterable[str] = ALL, *, files=None) -> Doc:
    """Reads the bytes of a .txtab file. `base_dir` is where reference= files are; without it they are not read.

    Never raises for a bad file: see Doc.recognized, Doc.ok, Doc.error and Doc.diagnostics.
    """
    names = tuple(extensions)
    known: dict = {kind: {k for n in names for k in EXTENSIONS[n].get(kind, {})} for kind in ("table", "column")}
    known["lines"] = [k for n in names for k in EXTENSIONS[n].get("lines", {})]
    if "archive" in names:
        known["open"], known["columns"] = _archive.storage(base_dir, files)
    doc = parse_core(data, base_dir, known)
    doc.open = known.get("open")
    if not doc.ok:
        return doc
    if "archive" in names:
        for t in doc.tables:
            for _ in range(_archive.stored(t.keys)[2]):
                doc.report("storage-invalid", t.line, t.label)
    _extensions.apply(doc, names)
    return doc


def parse_archive(data: bytes, base_dir: Optional[str] = None, extensions: Iterable[str] = ALL) -> Doc:
    """Reads the bytes of a .txtab.zip."""
    try:
        a = _archive.Archive(data)
    except Fail as f:
        doc = Doc()
        doc.error = f.diagnostic
        doc.diagnostics.append(f.diagnostic)
        return doc
    doc = parse(a.main, base_dir, extensions, files=a.files)
    if doc.ok and a.comment.startswith(b"# texttables=") and not _archive.comment_fits(a.comment, a.main):
        doc.report("archive-comment-mismatch")
    return doc


def load(path: Union[str, os.PathLike], extensions: Iterable[str] = ALL) -> Doc:
    """Reads a .txtab or .txtab.zip from a disk, with the files it refers to."""
    path = os.fspath(path)
    with open(path, "rb") as f:
        data = f.read()
    base = os.path.dirname(os.path.abspath(path))
    return (parse_archive if path.lower().endswith(".zip") else parse)(data, base, extensions)


def peek(data: bytes) -> Optional[str]:
    """The description of a .txtab or a .txtab.zip without the data, as it is written; None when it is not a Text Tables
    file. The data is not checked. Raises ValueError when the file cannot be read."""
    ours = lambda b: b.removeprefix(b"\xef\xbb\xbf").startswith(b"# texttables=")
    try:
        if data.startswith(b"PK"):
            a = _archive.Archive(data)
            if ours(a.comment):
                return a.comment.decode("utf-8", "replace")
            data = a.main
        return "".join(s + "\n" for s in _archive.description(data)) if ours(data) else None
    except Fail as f:
        raise ValueError(str(f.diagnostic)) from None
    except UnicodeDecodeError:
        raise ValueError(str(Diagnostic("encoding-invalid-bytes"))) from None
