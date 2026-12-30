"""The txtab command line: verify, peek, doc, ddl, dump, restore, describe, sum."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Iterable
from typing import Optional

from . import SPEC_VERSION, __version__, archive, connect, ddl, describe, document, sums
from . import dump as dumping
from . import restore as restoring
from .errors import Fail
from .parse import Doc
from .reader import load
from .write import WriteError, write_file


def err(*a: object) -> None:
    print(*a, file=sys.stderr)


def opened(path: str) -> Optional[Doc]:
    """The file, or None after saying what is wrong with it."""
    try:
        doc = load(path)
    except OSError as e:
        err(f"{path}: {e.strerror or e}")
        return None
    if doc.ok:
        return doc
    err(f"{path}: {doc.error or 'not a Text Tables file'}")
    return None


def output(text: str, path: Optional[str]) -> None:
    if path:
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    else:
        sys.stdout.write(text)


def cmd_verify(args: argparse.Namespace) -> int:
    worst = 0
    for path in args.files:
        try:
            doc = load(path)
        except OSError as e:
            err(f"{path}: {e.strerror or e}")
            worst = 2
            continue
        if not doc.recognized and doc.error is None:
            print(f"{path}: not a Text Tables file")
            worst = 2
            continue
        for d in sorted(doc.diagnostics, key=lambda d: d.line):
            print(f"{path}{f':{d.line}' if d.line else ''}: {'FAIL' if d.fails_verify else 'WARN'} {d.code}: {d.message}")
        found, problems = sums.check(path, doc) if doc.ok else ([], [])
        for p in problems:
            print(f"{path}: FAIL {p}")
        if not doc.verified or problems:
            print(f"{path}: FAIL")
            worst = max(worst, 1)
            continue
        tables = ", ".join(f"{t.label} ({len(t.records)} records)" if t.read else f"{t.label} (data not read)" for t in doc.tables) or "no tables"
        print(f"{path}: ok: {tables}" + "".join(f"; {os.path.basename(f)} matches" for f in found))
    return worst


def cmd_peek(args: argparse.Namespace) -> int:
    try:
        with open(args.file, "rb") as f:
            data = f.read()
        if args.file.lower().endswith(".zip"):
            a = archive.Archive(data)
            if a.comment.startswith(b"# texttables="):
                output(a.comment.decode("utf-8", "replace"), None)
                return 0
            data = a.main
        if not data.removeprefix(b"\xef\xbb\xbf").startswith(b"# texttables="):
            err(f"{args.file}: not a Text Tables file")
            return 2
        output("".join(s + "\n" for s in archive.description(data)), None)
    except OSError as e:
        err(f"{args.file}: {e.strerror or e}")
        return 2
    except (Fail, UnicodeDecodeError) as e:
        err(f"{args.file}: {e}")
        return 1
    return 0


def tell(notes: Iterable[str]) -> None:
    for n in dict.fromkeys(notes):
        err(f"note: {n}")


def cmd_dump(args: argparse.Namespace) -> int:
    path = args.output
    if os.path.exists(path) and not args.force:
        err(f"{path} is there already; --force replaces it")
        return 1
    try:
        with connect.connect(args.database) as db:
            d = dumping.dump(db, args.table, args.schema, not args.no_data)
            counts = write_file(path, d.tables, d.lines)
    except (connect.ConnectError, dumping.DumpError, WriteError, OSError) as e:
        err(f"{args.database.partition(':')[0]}: {e}")
        return 1
    except Exception as e:   # each driver has its own errors
        err(f"{args.database.partition(':')[0]}: {' '.join(str(e).split())}")
        return 1
    print(f"{path}: {len(counts)} tables, {sum(counts.values())} records")
    for what, n in sorted(d.left_out.items()):
        err(f"not in the file: {what}" + (f" ({n})" if n > 1 else ""))
    for old in sums.ALGORITHMS if args.force else ():   # they were about the file that was here
        if old not in (args.algorithm or ["sha256"]) and os.path.isfile(f"{path}.{old}"):
            err(f"{path}.{old} is about the file that was here before")
    if not args.no_sum:
        for algorithm in dict.fromkeys(args.algorithm or ["sha256"]):
            print(sums.write(path, Doc(), algorithm)[0])
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    doc = opened(args.file)
    if doc is None:
        return 1
    found, problems = sums.check(args.file, doc)
    wrong = [*map(str, problems), *(str(d) for d in doc.diagnostics if d.fails_verify)]
    for w in wrong:
        err(f"{args.file}: {w}")
    if wrong and not args.force:
        err("nothing was done; --force restores it all the same")
        return 1
    for f in found if not problems else ():
        print(f"{os.path.basename(f)} matches")
    dialect = args.database.partition(":")[0].lower()
    own = restoring.own_sql(doc, {"postgresql": "postgres"}.get(dialect, dialect))
    if own and not args.run_sql:
        err(f"{args.file} has SQL of its own. Read it, then allow it with --run-sql:")
        for s in own:
            err(f"  line {s['line']}: {s.get('statement') or 'the script ' + s['reference']}")
        return 1
    try:
        with connect.connect(args.database, create=True) as db:
            counts, notes = restoring.restore(doc, db, args.run_sql)
    except (connect.ConnectError, restoring.RestoreError) as e:
        err(f"{args.file}: {e}")
        return 1
    print(f"{len(counts)} tables, {sum(counts.values())} records: " + ", ".join(f"{n} ({c})" for n, c in counts.items()))
    tell(notes)
    return 0


def cmd_describe(args: argparse.Namespace) -> int:
    path = args.output or os.path.splitext(args.file)[0] + ".txtab"
    if path != "-" and os.path.exists(path) and not args.force:
        err(f"{path} is there already; --force replaces it")
        return 1
    if path != "-" and os.path.dirname(os.path.abspath(path)) != os.path.dirname(os.path.abspath(args.file)):
        err("the description has to be in the directory of the file it describes")
        return 1
    try:
        with open(args.file, "rb") as f:
            text = describe.describe(f.read(), os.path.basename(args.file), args.encoding, args.delim)
    except (OSError, ValueError, Fail) as e:
        err(f"{args.file}: {e}")
        return 1
    output(text, None if path == "-" else path)
    if path != "-":
        print(path)
    return 0


def cmd_ddl(args: argparse.Namespace) -> int:
    doc = opened(args.file)
    if doc is None:
        return 1
    try:
        s = ddl.script(doc, args.dialect)
        if args.data:
            if args.output:
                with open(args.output, "w", encoding="utf-8", newline="\n") as f:
                    f.writelines(q + ";\n" for q in restoring.statements(doc, s))
            else:
                for q in restoring.statements(doc, s):
                    sys.stdout.write(q + ";\n")
            tell(s.notes)
            return 0
    except (ddl.DdlError, UnicodeDecodeError) as e:
        err(f"{args.file}: {e}")
        return 1
    parts = {"pre-data": s.before, "post-data": s.after}
    chosen = parts[args.section] if args.section else [*s.before, *(["-- the data goes here"] if s.before and s.after else []), *s.after]
    output("".join(q + ("\n" if q.startswith("--") else ";\n") for q in chosen), args.output)
    tell(s.notes)
    return 0


def cmd_doc(args: argparse.Namespace) -> int:
    doc = opened(args.file)
    if doc is None:
        return 1
    name = os.path.basename(args.file)
    output(document.markdown(doc, args.title or name.removesuffix(".zip").removesuffix(".txtab")), args.output)
    return 0


def cmd_sum(args: argparse.Namespace) -> int:
    doc = opened(args.file)
    if doc is None:
        return 1
    try:
        for algorithm in dict.fromkeys(args.algorithm or ["sha256"]):
            target, names = sums.write(args.file, doc, algorithm)
            print(f"{target}: {', '.join(names)}")
    except (OSError, ValueError) as e:
        err(f"{args.file}: {e}")
        return 1
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", newline="\n")
    p = argparse.ArgumentParser(prog="txtab", description="Text Tables (.txtab) tools.")
    p.add_argument("--version", action="version", version=f"txtab {__version__} (Text Tables {SPEC_VERSION})")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("verify", help="check files, their data and the checksum files next to them")
    c.add_argument("files", nargs="+")
    c.set_defaults(func=cmd_verify)

    c = sub.add_parser("peek", help="print the description without the data")
    c.add_argument("file")
    c.set_defaults(func=cmd_peek)

    c = sub.add_parser("ddl", help="print the SQL that makes the tables; what the database cannot do goes to stderr")
    c.add_argument("dialect", help=", ".join(ddl.RULES) + "; a version may follow: postgres-17")
    c.add_argument("file")
    g = c.add_mutually_exclusive_group()
    g.add_argument("--section", choices=["pre-data", "post-data"], help="only what comes before or after the data")
    g.add_argument("--data", action="store_true", help="with INSERT statements for the data")
    c.add_argument("-o", "--output")
    c.set_defaults(func=cmd_ddl)

    where = "sqlite:shop.db, duckdb:shop.duckdb, postgres://user@host/shop, mysql://user@host/shop or mariadb://user@host/shop"
    c = sub.add_parser("dump", help="write the tables of a database, with their description and data, into a file")
    c.add_argument("database", help=where.replace("duckdb:shop.duckdb, ", ""))
    c.add_argument("-o", "--output", required=True, help="a .txtab, or a .txtab.zip")
    c.add_argument("-t", "--table", action="append", help="only this table; may repeat")
    c.add_argument("--schema", help="of PostgreSQL; public when not given")
    c.add_argument("--no-data", action="store_true", help="the description only")
    c.add_argument("--force", action="store_true", help="replace the file if it is there")
    g = c.add_mutually_exclusive_group()
    g.add_argument("-a", "--algorithm", action="append", choices=list(sums.ALGORITHMS), help="of the checksum file: sha256 when not given; may repeat")
    g.add_argument("--no-sum", action="store_true", help="no checksum file")
    c.set_defaults(func=cmd_dump)

    c = sub.add_parser("restore", help="make the tables of a file in a database and fill them; never drops or changes a table")
    c.add_argument("file")
    c.add_argument("database", help=where)
    c.add_argument("--run-sql", action="store_true", help="also run the SQL that is written in the file")
    c.add_argument("--force", action="store_true", help="also when a checksum differs or a check fails")
    c.set_defaults(func=cmd_restore)

    c = sub.add_parser("describe", help="write a .txtab that describes a CSV file next to it")
    c.add_argument("file")
    c.add_argument("-o", "--output", help="- is the screen; the name of the file with .txtab when not given")
    c.add_argument("--encoding", help="utf-8 when not given")
    c.add_argument("--delim", help="a character, or comma, tab, semicolon, pipe; guessed when not given")
    c.add_argument("--force", action="store_true", help="replace the file if it is there")
    c.set_defaults(func=cmd_describe)

    c = sub.add_parser("doc", help="write the description as a page of Markdown")
    c.add_argument("file")
    c.add_argument("-o", "--output")
    c.add_argument("--title")
    c.set_defaults(func=cmd_doc)

    c = sub.add_parser("sum", help="write a checksum file for a file and those it refers to")
    c.add_argument("file")
    c.add_argument("-a", "--algorithm", action="append", choices=list(sums.ALGORITHMS), help="sha256 when not given; may repeat")
    c.set_defaults(func=cmd_sum)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
