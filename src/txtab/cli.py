"""The txtab command line: verify, peek, sql, describe."""

from __future__ import annotations

import argparse
import sys
import zipfile
from typing import Optional

from . import __version__, apply_sql, describe_csv, load
from .text import decoder_for, sniff_bom


def _err(*a: object) -> None:
    print(*a, file=sys.stderr)


def cmd_verify(args: argparse.Namespace) -> int:
    worst = 0
    for path in args.files:
        f = load(path)
        if not f.doc.recognized:
            print(f"{path}: not a Text Tables file")
            worst = max(worst, 2)
            continue
        for d in f.diagnostics:
            where = f":{d.line}" if d.line else ""
            print(f"{path}{where}: {d.severity} {d.code}: {d.message}")
        if f.gap:
            print(f"{path}: not checked: {f.gap}")
            worst = max(worst, 2)
            continue
        if f.verified:
            tables = ", ".join(f"{t.label} ({t.rows} rows)" for t in f.doc.tables) or "no tables"
            print(f"{path}: ok — {tables}")
        else:
            worst = max(worst, 1)
            print(f"{path}: FAIL")
    return worst


def cmd_peek(args: argparse.Namespace) -> int:
    path = args.file
    if path.lower().endswith(".zip"):
        with zipfile.ZipFile(path) as zf:
            comment = zf.comment
        if comment and not args.full:
            try:
                sys.stdout.write(comment.decode("utf-8").rstrip("\n") + "\n")
                return 0
            except UnicodeDecodeError:
                _err("the ZIP comment is not UTF-8; reading the main file")
    f = load(path, open_data=False)
    if not f.doc.recognized:
        _err(f"{path}: not a Text Tables file")
        return 2
    if not f.doc.ok:
        _err(f"{path}: {f.doc.error}")
    for s in f.doc.system_lines:
        print(s.text)
    return 0 if f.doc.ok else 1


def cmd_sql(args: argparse.Namespace) -> int:
    f = load(args.file, open_data=False)
    if not f.doc.ok:
        _err(f"{args.file}: {f.doc.error or 'not a Text Tables file'}")
        return 1
    applied = apply_sql(f.doc, args.dialect, strict=args.strict, section=args.section, source=f.source)
    for w in applied.warnings:
        _err(f"{args.file}{f':{w.line}' if w.line else ''}: {w.severity} {w.code}: {w.message}")
    for s in applied.statements:
        text = s.text.rstrip()
        print(text if text.endswith(";") else text + ";")
    return 0


def cmd_describe(args: argparse.Namespace) -> int:
    with open(args.file, "rb") as fh:
        data = fh.read()
    bom = sniff_bom(data)
    enc = bom[0] if bom else args.encoding
    try:
        text = (decoder_for(enc) or decoder_for("UTF-8"))(data[bom[1]:] if bom else data)
    except UnicodeDecodeError:
        _err(f"{args.file}: does not decode as {enc}; pass --encoding")
        return 1
    try:
        out = describe_csv(text, args.file.replace("\\", "/").rsplit("/", 1)[-1])
    except ValueError as e:
        _err(f"{args.file}: {e}")
        return 1
    if args.output:
        with open(args.output, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(out)
    else:
        sys.stdout.write(out)
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="txtab", description="Text Tables (.txtab) tools.")
    p.add_argument("--version", action="version", version=f"txtab {__version__} (Text Tables 0.1)")
    sub = p.add_subparsers(dest="cmd", required=True)

    v = sub.add_parser("verify", help="check files; rows-mismatch and columns-mismatch fail")
    v.add_argument("files", nargs="+")
    v.set_defaults(func=cmd_verify)

    k = sub.add_parser("peek", help="print the system lines: the schema without the data")
    k.add_argument("file")
    k.add_argument("--full", action="store_true", help="for an archive, read the main file instead of the comment")
    k.set_defaults(func=cmd_peek)

    s = sub.add_parser("sql", help="print the SQL statements for a dialect, in execution order")
    s.add_argument("dialect")
    s.add_argument("file")
    s.add_argument("--section", choices=["pre-data", "post-data"])
    s.add_argument("--strict", action="store_true", help="skip statements whose version differs")
    s.set_defaults(func=cmd_sql)

    dsc = sub.add_parser("describe", help="describe a plain CSV/TSV as Text Tables")
    dsc.add_argument("file")
    dsc.add_argument("-o", "--output")
    dsc.add_argument("--encoding", default="UTF-8")
    dsc.set_defaults(func=cmd_describe)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
