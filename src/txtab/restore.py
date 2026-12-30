"""A .txtab -> the tables in a database, with their data. It makes new tables; it never drops or changes any."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator


from .connect import Database
from .ddl import RULES, DdlError, Script, quote, script, tables, value
from .parse import Doc, Table

ROWS, SIZE = 500, 500_000
"""Records, and characters, of one INSERT."""

# moments are written in UTC without saying so; a 0 stays a 0 in a numbered column; 0000-00-00 comes back as it was
SESSION = dict.fromkeys(("mysql", "mariadb"), ("set time_zone = '+00:00'", "set sql_mode = 'STRICT_ALL_TABLES,NO_AUTO_VALUE_ON_ZERO'"))
"""Statements that make the connection read the values as they are written."""


class RestoreError(Exception):
    """The tables were not made, or not all of them."""


def statements(doc: Doc, s: Script) -> Iterator[str]:
    """All the SQL that makes the tables and fills them, in order."""
    db = s.dialect.partition("-")[0]
    yield from SESSION.get(db, ())
    yield from s.before
    described = {t["name"]: t for t in tables(doc)}
    for n in s.order:
        t, columns = doc.table(n), described[n]["columns"]
        if not t.read:
            raise DdlError(f"{n}: the data in {t.reference} cannot be read")
        if not t.records:
            continue
        at = [(c["position"], c) for c in columns if c["position"] < (t.width or 0)]
        own = [q.format(table=quote(n, db)) for k in ("before_data", "after_data") for q in RULES[db]["identity"].get(k, []) if "identity_insert" in q] if any(c.get("identity") for c in columns) else []
        yield from own[:1]
        head = f"insert into {quote(n, db)} ({', '.join(quote(c['name'], db) for _, c in at)}) values\n"
        first = RULES[db]["keys"]["foreign_key"] == "in_table, target first"
        for records in _levels(t) if first else [t.records]:
            part, size = [], 0
            for r in records:
                row = "(" + ", ".join([value(r[p], c, db) for p, c in at]) + ")"
                if part and (len(part) == ROWS or size + len(row) > SIZE):
                    yield head + ",\n".join(part)
                    part, size = [], 0
                part.append(row)
                size += len(row)
            yield head + ",\n".join(part)
        yield from own[1:]
    yield from s.after


def _levels(t: Table) -> list[list]:
    """The records in groups: those that refer to records of the same table come in a later group than these."""
    links = [([t.bindings[c] for c in f["columns"]], [t.bindings[c] for c in f["target"]]) for f in t.foreign_keys if f["table"] == t.name]
    links = [(a, b) for a, b in links if None not in a + b]
    left, out = t.records, []
    while links and left:
        there = [{tuple(r[p] for p in b) for r in left} for _, b in links]
        ready, later = [], []
        for r in left:
            waits = any(None not in (k := tuple(r[p] for p in a)) and k in keys for (a, _), keys in zip(links, there))
            (later if waits else ready).append(r)
        if not ready:
            break   # a circle: the database will say so
        out.append(ready)
        left = later
    return [*out, left] if left else out


def own_sql(doc: Doc, dialect: str) -> list[dict]:
    """The sql- lines of the file that a restore would run."""
    from .ddl import matches
    return [s for s in doc.sql if s["keyword"] != "sql-dql" and matches(s["dialect"], dialect)]


def restore(doc: Doc, db: Database, run_sql: bool = False) -> tuple[dict[str, int], list[str]]:
    """Makes the tables of `doc` in `db`. -> (records per table, notes: what the database cannot do)

    The SQL written in the file runs only with `run_sql`; without it a file that has some is refused, because it may come
    from anyone. A failure leaves the database as it was, but for MySQL and MariaDB, which cannot take back a CREATE TABLE.
    """
    if own_sql(doc, db.dialect) and not run_sql:
        raise RestoreError("the file has SQL of its own, which was not allowed to run")
    try:
        s = script(doc, db.dialect)
    except DdlError as e:
        raise RestoreError(str(e)) from e
    done, q = 0, ""
    db.begin()
    try:
        for q in statements(doc, s):
            for one in _split(q) if db.dialect == "sqlite" else [q]:
                db.execute(one)
            done += 1
        counts = {n: db.query(f"select count(*) from {quote(n, db.dialect)}")[0][0] for n in s.order}
        wrong = [f"{n} has {c} records instead of {len(doc.table(n).records)}" for n, c in counts.items() if c != len(doc.table(n).records)]
        if wrong:
            raise RestoreError("; ".join(wrong))
        if db.dialect == "sqlite":
            lost = db.query("pragma foreign_key_check")
            if lost:
                raise RestoreError(f"{len(lost)} records refer to nothing, the first in {lost[0][0]}")
        db.commit()
    except Exception as e:
        try:
            db.rollback()
        except Exception:   # the connection may be gone; the first error is the one to tell
            pass
        partly = " Tables made before it are still there." if done and db.dialect in ("mysql", "mariadb") else " Nothing was changed."
        if isinstance(e, RestoreError):
            raise RestoreError(f"{e}.{partly}") from e
        where = re.sub(r"\s+", " ", q)[:120]
        raise RestoreError(f"{' '.join(str(e).split())} in: {where}.{partly}") from e
    return counts, s.notes


def _split(sql: str) -> list[str]:
    """SQLite runs one statement at a time."""
    if ";" not in sql:
        return [sql]
    out, rest = [], ""
    for part in re.split(r"(?<=;)", sql):
        rest += part
        if sqlite3.complete_statement(rest):
            out.append(rest)
            rest = ""
    return out + ([rest] if rest.strip() else [])
