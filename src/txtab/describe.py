"""A CSV file -> a .txtab that describes it, without rewriting it: the columns, their types, the number of records."""

from __future__ import annotations

import re
from typing import Optional

from .errors import CORE, Fail
from .parse import codec_of, csv_records, fits, value_fits
from .write import identifier, kv

TYPES = ["int", "long", "decimal", "double", "boolean", "date", "datetime", "datetimetz", "time", "uuid"]
NULLS = ["NULL", "null", "NA", "N/A", "\\N", "NaN", "None", "-"]
"""What stands for a missing value in many exports. Taken for one only when all the other values are of one type."""
SAMPLE = 1 << 16


def guess_delim(text: str) -> str:
    """The delimiter that gives the most fields, the same number in every record of the beginning."""
    head = text[:SAMPLE]
    if len(text) > SAMPLE:
        head = head[:head.rfind("\n") + 1] or head
    best = ("comma", 1)
    for name, d in CORE["names"]["delim"].items():
        try:
            widths = {len(f) for _, f in csv_records(head, d, '"')}
        except Exception:   # not quoted like this
            continue
        if len(widths) == 1 and (w := widths.pop()) > best[1]:
            best = (name, w)
    return best[0]


def infer(values: list[str]) -> tuple[Optional[str], Optional[str]]:
    """-> type and null marker; None when there is nothing to say"""
    some = {v for v in values if v != ""}
    if not some:
        return None, None
    for marker in [None, *(m for m in NULLS if m in some)]:
        left = some - {marker}
        if not left:
            continue
        if any(re.match(r"-?0\d", v) and not re.search(r"[-:T]", v[1:]) for v in left):
            break   # codes with leading zeros are not numbers
        for t in TYPES:
            if t == "boolean" and left <= {"0", "1"}:
                continue
            if all(value_fits({"type": t}, v) for v in left):
                return t, marker
    return "string", None


def describe(data: bytes, file_name: str, encoding: Optional[str] = None, delim: Optional[str] = None) -> str:
    """The text of a .txtab for a CSV file next to it, called `file_name`. The encoding is UTF-8 when it is not given; the
    delimiter (a character, or comma, tab, semicolon, pipe) is guessed. Raises ValueError when it cannot be read as a table."""
    label = encoding or "utf-8"
    codec = codec_of(label)
    if codec is None:
        raise ValueError(f"the encoding {label} is not known")
    for mark, name in ((b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")):
        if data.startswith(mark):
            data, codec, encoding = data[len(mark):], name, None
            break
    try:
        text = data.decode(codec)
    except UnicodeDecodeError as e:
        raise ValueError(f"not {label}, at byte {e.start}: name the encoding") from None
    if "\0" in text:
        raise ValueError(f"not {label}: it has U+0000")
    delim = delim or guess_delim(text)
    if not fits("delim", delim):
        raise ValueError(f"{delim} is no delimiter")
    try:
        records = list(csv_records(text, CORE["names"]["delim"].get(delim, delim), '"'))
    except Fail as f:
        raise ValueError(str(f.diagnostic)) from None
    if not records:
        raise ValueError("the file is empty")
    header, rows = records[0][1], records[1:]
    for line, r in rows:
        if len(r) != len(header):
            raise ValueError(f"line {line} has {len(r)} fields, the header row has {len(header)}")
    if len(set(header)) != len(header):
        raise ValueError("two columns have the same header")
    out = ["# texttables=1", "# table " + kv({"name": identifier(re.sub(r"\.[^.]*$", "", file_name), set()), "reference": file_name, "delim": delim,
                                               "encoding": encoding if encoding and codec_of(encoding) != "utf-8" else None, "rows": len(rows)})]
    used: set[str] = set()
    for i, h in enumerate(header):
        name = identifier(h, used)
        typ, null = infer([r[i] for _, r in rows])
        out.append("# column " + kv({"name": name, "title": h if h != name else None, "type": typ, "null": null}))
    return "\n".join(out) + "\n"
