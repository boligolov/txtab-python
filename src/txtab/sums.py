"""Checksum files next to the data, as sha256sum and md5sum write them: orders.txtab.sha256.

A line has the hash, two characters (a space, and a space or *) and the name of a file in the same directory. The file
lists the .txtab and every file it refers to, so `sha256sum -c orders.txtab.sha256` checks them all without this program.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass

from .archive import stored
from .parse import Doc

ALGORITHMS = {"sha256": 64, "sha512": 128, "sha1": 40, "md5": 32}
"""Name, which is also the extension of the file -> hex digits."""


def digest(path: str, algorithm: str) -> str:
    h = hashlib.new(algorithm, usedforsecurity=False)
    with open(path, "rb") as f:
        while block := f.read(1 << 20):
            h.update(block)
    return h.hexdigest()


def companions(path: str, doc: Doc) -> list[str]:
    """The files a document on a disk refers to, relative to its directory, each once: data, column files, SQL scripts."""
    base = os.path.dirname(os.path.abspath(path))
    if path.lower().endswith(".zip"):
        return []
    out = []
    for t in doc.tables:
        if t.reference is None:
            continue
        if stored(t.keys)[0] == "columns":
            root = os.path.join(base, *t.reference.split("/"))
            out += sorted(os.path.relpath(os.path.join(d, f), base) for d, _, fs in os.walk(root) for f in fs if f.endswith(".col"))
        else:
            out.append(t.reference)
    out += [s["reference"] for s in doc.sql if "reference" in s]
    return list(dict.fromkeys(os.path.normpath(x).replace(os.sep, "/") for x in out))


def write(path: str, doc: Doc, algorithm: str = "sha256") -> tuple[str, list[str]]:
    """Writes the checksum file next to `path`. -> (its path, the files in it). Raises OSError when a file is missing."""
    if algorithm not in ALGORITHMS:
        raise ValueError(f"{algorithm} is not one of {', '.join(ALGORITHMS)}")
    base, names = os.path.dirname(os.path.abspath(path)), [os.path.basename(path), *companions(path, doc)]
    if any("\n" in n or "\r" in n for n in names):
        raise ValueError("a file name with a line break")
    lines = [f"{digest(os.path.join(base, n), algorithm)}  {n}\n" for n in names]
    target = f"{path}.{algorithm}"
    with open(target, "w", encoding="utf-8", newline="\n") as f:
        f.writelines(lines)
    return target, names


@dataclass(frozen=True)
class Problem:
    file: str
    """The checksum file."""
    name: str
    message: str

    def __str__(self) -> str:
        return f"{self.name}: {self.message} ({os.path.basename(self.file)})"


def check(path: str, doc: Doc) -> tuple[list[str], list[Problem]]:
    """Checks every checksum file next to `path`. -> (the checksum files found, what is wrong)"""
    base, found, problems = os.path.dirname(os.path.abspath(path)), [], []
    for algorithm, length in ALGORITHMS.items():
        file = f"{path}.{algorithm}"
        if not os.path.isfile(file):
            continue
        found.append(file)
        listed = set()
        with open(file, encoding="utf-8-sig", errors="replace") as f:
            lines = f.read().splitlines()
        for i, line in enumerate(lines, 1):
            if not line.strip():
                continue
            m = re.fullmatch(rf"([0-9A-Fa-f]{{{length}}}) [ *](.+)", line)
            if not m:
                problems.append(Problem(file, f"line {i}", f"not a {algorithm} hash and a file name"))
                continue
            name = os.path.normpath(m[2]).replace(os.sep, "/")
            if os.path.isabs(m[2]) or name.split("/")[0] == ".." or ":" in name:
                problems.append(Problem(file, m[2], "outside the directory: not checked"))
                continue
            listed.add(name)
            try:
                same = digest(os.path.join(base, name), algorithm) == m[1].lower()
            except OSError:
                problems.append(Problem(file, name, "cannot be read"))
                continue
            if not same:
                problems.append(Problem(file, name, "the checksum differs"))
        for name in [os.path.basename(path), *companions(path, doc)]:
            if name not in listed:
                problems.append(Problem(file, name, "has no checksum"))
    return found, problems
