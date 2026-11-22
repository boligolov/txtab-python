""".txtab.zip: main file first, references resolved against entries, the ZIP comment (archive.md)."""

from __future__ import annotations

import io
import os
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from typing import Optional

from .errors import Diagnostic, diag
from .external import Gap, OpenResult, Source, open_table
from .model import Doc
from .parse import parse

METHOD_NAMES = {0: "Store", 8: "Deflate", 9: "Deflate64", 12: "BZIP2", 14: "LZMA", 93: "Zstandard"}
ALLOWED_METHODS = set(METHOD_NAMES)
DECODED_METHODS = {0, 8, 12, 14} | ({93} if hasattr(zipfile, "ZIP_ZSTANDARD") else set())


@dataclass
class CommentInfo:
    present: bool = False
    bytes: int = 0
    valid: bool = False
    """UTF-8 and a valid prefix of the main file."""
    text: Optional[str] = None
    truncated: bool = False
    flag_line: Optional[int] = None
    kept_tables: list[Optional[str]] = field(default_factory=list)
    contains_comments: bool = False
    equals_main_without_data: bool = False
    keywords: list[str] = field(default_factory=list)


@dataclass
class ArchiveResult:
    doc: Doc
    entries: list[str] = field(default_factory=list)
    main_name: Optional[str] = None
    comment: CommentInfo = field(default_factory=CommentInfo)
    source: Optional[Source] = None
    gap: Optional[str] = None
    opened: dict[int, OpenResult] = field(default_factory=dict)
    """storage=columns tables opened during verification, by table index."""


def _fail_doc(code: str, message: str) -> Doc:
    d = diag(code, message)
    return Doc(recognized=True, ok=False, error=d, diagnostics=[d])


class ArchiveSource:
    """Archive entries first (relative to the main file), then the file system next to the archive."""

    def __init__(self, zf: zipfile.ZipFile, base: str, outside: Optional[Source]):
        self.zf = zf
        self.base = base
        self.outside = outside
        self.by_name = {i.filename: i for i in zf.infolist()}

    def read(self, path: str) -> Optional[bytes]:
        info = self.by_name.get(posixpath.normpath(self.base + path))
        if info is not None and not info.is_dir():
            if info.flag_bits & 1:
                raise Gap(f"{info.filename} is encrypted")
            if info.compress_type not in DECODED_METHODS:
                raise Gap(f"{METHOD_NAMES.get(info.compress_type, info.compress_type)} is not implemented here")
            return self.zf.read(info)
        return self.outside.read(path) if self.outside else None

    def list(self, directory: str) -> Optional[list[str]]:
        prefix = posixpath.normpath(self.base + directory) + "/"
        names = set()
        for n in self.by_name:
            if not n.startswith(prefix) or n == prefix:
                continue
            rest = n[len(prefix):]
            slash = rest.find("/")
            names.add(rest if slash < 0 else rest[:slash + 1])
        if names:
            return sorted(names)
        return self.outside.list(directory) if self.outside else None


def parse_archive(data: bytes, archive_name: str, outside: Optional[Source] = None) -> ArchiveResult:
    """Parses a .txtab.zip. `archive_name` is its file name (for the main-file rule); `outside` reads next to it."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        doc = _fail_doc("zip-main-not-first", str(e))
        doc.recognized = False
        return ArchiveResult(doc)
    infos = zf.infolist()
    entries = [i.filename for i in infos]
    main = infos[0] if infos else None
    if main is None or main.is_dir() or not main.filename.endswith(".txtab"):
        return ArchiveResult(_fail_doc("zip-main-not-first", f"the first entry is "
                                                             f"{main.filename if main else 'missing'}, not a .txtab"),
                             entries)
    base = re.sub(r"\.zip$", "", os.path.basename(archive_name), flags=re.I)
    main_base = posixpath.basename(main.filename)
    if main_base != base and main_base != "data.txtab":
        return ArchiveResult(_fail_doc("zip-main-bad-name", f"main file {main.filename}; expected {base} or "
                                                            f"data.txtab"), entries)
    if main.flag_bits & 1:
        return ArchiveResult(_fail_doc("zip-encrypted", f"{main.filename} is encrypted and no password was given"),
                             entries)
    if main.compress_type not in ALLOWED_METHODS:
        return ArchiveResult(_fail_doc("zip-unsupported-compression", f"{main.filename} uses compression method "
                                                                      f"{main.compress_type}"), entries)
    if main.compress_type not in DECODED_METHODS:
        return ArchiveResult(Doc(recognized=True), entries,
                             gap=f"{METHOD_NAMES[main.compress_type]} decompression is not implemented here")

    doc = parse(zf.read(main))
    directory = main.filename[:main.filename.rfind("/") + 1]
    source = ArchiveSource(zf, directory, outside)
    res = ArchiveResult(doc, entries, main.filename, source=source)
    if not doc.ok:
        return res
    for t in doc.tables:
        if t.storage != "columns":
            continue
        r = open_table(t, source)
        res.opened[t.index] = r
        if r.gap:
            res.gap = r.gap
            continue
        if r.error:
            doc.ok = False
            doc.error = r.error
            doc.diagnostics.append(r.error)
            return res
    res.comment = _read_comment(zf.comment, doc, doc.diagnostics)
    return res


def _read_comment(raw: bytes, doc: Doc, d: list[Diagnostic]) -> CommentInfo:
    info = CommentInfo()
    if not raw:
        return info
    info.present = True
    info.bytes = len(raw)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        d.append(diag("zip-comment-not-utf8", "the archive comment is not UTF-8"))
        return info
    info.text = text
    lines = [x[:-1] if x.endswith("\r") else x for x in text.split("\n")]
    if lines and lines[-1] == "":
        lines.pop()
    P = doc.prefix

    def is_sys(x: str) -> bool:
        return x == P or x.startswith(P + " ")

    def kw(x: str) -> str:
        return "--" if x == P else x[len(P) + 1:].split(" ", 1)[0]

    if not lines or not lines[0].startswith(P + " texttables=") or not all(is_sys(x) for x in lines):
        d.append(diag("zip-comment-not-prefix", "the archive comment is not a Text Tables prefix of the main file"))
        return info
    info.keywords = sorted({kw(x) for x in lines[1:]})
    info.contains_comments = any(kw(x) == "--" for x in lines[1:])
    flag = next((k for k, x in enumerate(lines) if x == f"{P} meta-comment-truncated"), -1)
    info.truncated = flag >= 0
    info.flag_line = flag + 1 if flag >= 0 else None
    info.kept_tables = []
    for x in lines:
        if kw(x) == "table":
            m = re.search(r"(?:^| )name=(\S+)", x[len(P) + 7:])
            info.kept_tables.append(m.group(1) if m else None)
    main_all = [s.text for s in doc.system_lines]
    main = [s.text for s in doc.system_lines if s.keyword != "--"]
    info.equals_main_without_data = lines == main_all
    body = [x for k, x in enumerate(lines) if not (k == flag and flag == 1)]
    j = 0
    sub = True
    for x in body:
        while j < len(main) and main[j] != x:
            j += 1
        if j == len(main):
            sub = False
            break
        j += 1
    tables_kept = all(s.text in body for s in doc.system_lines if s.keyword == "table")
    complete = len(body) == len(main)
    if not sub or body[0] != main[0] or not tables_kept or (not info.truncated and not complete) or (
            flag >= 0 and flag != 1):
        d.append(diag("zip-comment-disagree", "the archive comment disagrees with the main file"))
        return info
    info.valid = True
    return info
