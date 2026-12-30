"""A description -> CREATE TABLE for a database, by the rules of the specification: data/ddl.json.

>>> s = script(doc, "postgres")
>>> s.before, s.after      # statements before and after the data
>>> s.notes                # what the database cannot do
>>> list(statements(doc, s))   # the same with INSERT statements for the data

Nothing is dropped silently: whatever a database cannot do is in the notes.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field

from .errors import _load
from .parse import SQL_TYPE, Doc, Table, is_dialect, scalar_fits, type_of, unescape
from .parse import elements as array_of

RULES = _load("ddl.json")["dialects"]
INT = ("byte", "short", "int", "long")
PARAMS = {"string": ["length"], "binary": ["length"], "decimal": ["precision", "scale"], "time": ["fraction"], "datetime": ["fraction"], "datetimetz": ["fraction"]}


def parse_type(t):
    m = re.fullmatch(r"([a-z0-9]+)(?:\((\d+)(?:,(\d+))?\))?(\[\])?", t)
    return m[1], m[2] and int(m[2]), m[3] and int(m[3]), bool(m[4])


class DdlError(ValueError):
    """The tables cannot be made in this database."""


@dataclass
class Script:
    dialect: str
    before: list[str] = field(default_factory=list)
    """Statements before the data: what the file has for it, then the tables."""
    after: list[str] = field(default_factory=list)
    """After the data: counters, comments, indexes, foreign keys, and what the file has for it."""
    notes: list[str] = field(default_factory=list)
    order: list[str] = field(default_factory=list)
    """The tables in the order to fill them."""
    schemas: bool = False
    """The tables are in the schemas of the file."""


def kept_as_text(col, db):
    """Does the database keep the values as text, so that it cannot compare them?"""
    b, p, s, _ = parse_type(col["type"])
    return bool(rule(col, db, b, p, s).get("text"))


def rule(col, db, b, p, s, key=False):
    """The rule for a type that is no array, with its SQL filled in."""
    given = {k: v for k, v in zip(PARAMS.get(b, []), (p, s)) if v is not None}
    if "precision" in given:
        given.setdefault("scale", 0)
    rules = RULES[db]["types"][b + " unsigned" if b in INT and col.get("unsigned") else b]
    for r in rules if isinstance(rules, list) else [rules]:
        r = {"sql": r} if isinstance(r, str) else r
        if set(r.get("with", ())) <= set(given) and all(given[k] <= m for k, m in r.get("max", {}).items() if k in given) and (key or not r.get("key")):
            return {**r, "sql": r["sql"].format(**given)}
    raise DdlError(f"{col['name']}: no type for {col['type']} in {db}")


def sqltype(col, db, notes, key=False):
    if col.get("sql-type"):
        return col["sql-type"]
    b, p, s, arr = parse_type(col["type"])
    types = RULES[db]["types"]
    note = lambda n: notes.append(f"{col['name']}: {n}")
    if arr:
        r = types["array"]
        if isinstance(r, dict):
            note(r["note"])
            return r["sql"]
        return r.replace("{type}", sqltype({**col, "type": col["type"][:-2]}, db, notes))
    r = rule(col, db, b, p, s, key)
    if "note" in r:
        note(r["note"])
    return r["sql"]


def quote(n, db):
    q = RULES[db]
    limit = q.get("name_max")
    if limit and len(n.encode() if limit["in"] == "bytes" else n) > limit["length"]:
        raise DdlError(f"{RULES[db]['name']}: the name is too long: {n}")
    if any(c in n for c in q.get("not_in_names", "")):
        raise DdlError(f"{q['name']}: a name cannot have {q['not_in_names']}: {n}")
    a, b = q["quote"]
    return a + n.replace(b, b + b) + b


def text(s, db):
    lit = RULES[db]["literals"]
    if lit.get("backslash_doubled"):
        s = s.replace("\\", "\\\\")
    return lit["string"].replace("{}", s.replace("'", "''"))


def elements(v):
    """The elements of a JSON array, each as it is written: 1.50 stays 1.50."""
    out, i, decoder = [], v.index("[") + 1, json.JSONDecoder()
    skip = lambda i: re.compile(r"[ \t\r\n,]*").match(v, i).end()
    i = skip(i)
    while v[i] != "]":
        _, end = decoder.raw_decode(v, i)
        out.append(v[i:end])
        i = skip(end)
    return out


def wrong(v, col):
    return DdlError(f"{col['name']}: {json.dumps(v, ensure_ascii=False)} is not a {col['type']}")


def hexadecimal(v, col):
    try:
        return base64.b64decode(v, validate=True).hex()
    except ValueError:
        raise wrong(v, col) from None


def value(v, col, db):
    if v is None:
        return "NULL"
    b, p, s, arr = parse_type(col["type"])
    lit = RULES[db]["literals"]
    if arr:
        if lit["array"] == "json":
            return text(v, db)
        if array_of(v) is None:
            raise wrong(v, col)
        one = {**col, "type": col["type"][:-2]}
        a = [None if x == "null" else x if b == "json" or x[0] != '"' else json.loads(x) for x in elements(v)]
        if lit["array"] == "{}":
            if b == "binary":
                a = [None if x is None else "\\x" + hexadecimal(x, col) for x in a]
            return text("{" + ",".join("NULL" if x is None else '"' + x.replace("\\", "\\\\").replace('"', '\\"') + '"' for x in a) + "}", db)
        return "[" + ",".join(value(x, one, db) for x in a) + "]"
    if b in INT or b == "decimal":
        return v
    if b in ("float", "double"):
        if v.lstrip("-") in ("NaN", "Infinity"):
            if "special_numbers" not in lit:
                raise DdlError(f"{RULES[db]['name']} has no {v}")
            return lit["special_numbers"].replace("{}", v)
        return f"to_binary_double('{v}')" if db == "oracle" else v
    if b == "boolean":
        yes = v in col.get("true", ["true", "1"])
        return lit["boolean"][0 if yes else 1]
    if b == "date":
        return lit["date"].replace("{}", v)
    if b == "datetime":
        return lit["datetime"].replace("{}", v.replace("T", lit["separator"]))
    if b == "datetimetz":
        m = re.fullmatch(r"(.{10})T(\d\d:\d\d)(:\d\d)?(\.\d+)?(Z|[+-]\d\d:\d\d)", v)
        if m is None or not scalar_fits("datetimetz", {}, {}, v):
            raise wrong(v, col)
        u = dt.datetime.fromisoformat(f"{m[1]}T{m[2]}{m[3] or ':00'}" + ("+00:00" if m[5] == "Z" else m[5])).astimezone(dt.timezone.utc)   # the fraction has no part in it
        u = u.strftime("%Y-%m-%d" + lit["separator"] + "%H:%M:%S").rjust(19, "0") + (m[4] or "")
        return lit["datetimetz"].replace("{}", u + {"utc, left out": "", "+00:00": "+00:00"}.get(lit["offset"], " +00:00"))
    if b == "binary":
        return lit["binary"].replace("{}", hexadecimal(v, col))
    return text(v, db)


def short(name):
    """A generated name that fits every database."""
    return name if len(name.encode()) <= 60 else name[:40] + "_" + hashlib.sha256(name.encode()).hexdigest()[:8]


def ordered(ts, db, own=(), schemas=False):
    """Tables in the order to create them, with the foreign keys the database can have. `own`: tables made by other SQL."""
    place = lambda t: t["schema"] if in_schema(t, db, schemas) else None
    apart = RULES[db].get("schemas", {}).get("foreign_key") != "in one schema"
    ts = [{**t, "foreign-key": [f for f in t.get("foreign-key", []) if apart or "to" not in f or place(f["to"]) == place(t)],
           "notes": [*t.get("notes", []), *(f"the foreign key to {f['table']} is left out: it is in another schema" for f in t.get("foreign-key", []) if not apart and "to" in f and place(f["to"]) != place(t))]} for t in ts]
    K = RULES[db]["keys"]
    if K["foreign_key"] == "none":
        return ts
    keys = {}
    for t in ts:
        full = {c["name"] for c in t["columns"] if c.get("required")} | set(t.get("primary-key", []))
        keys[t["name"]] = [t.get("primary-key", []), *(u for u in t.get("unique", []) if K["unique"] != "index where not null" or set(u) <= full)]
    first, reach = K["foreign_key"] == "in_table, target first", {k: {t["name"]: {t["name"]} for t in ts} for k in ("on-delete", "on-update")}
    done, todo = [], list(ts)
    while todo:
        left = {t["name"] for t in todo}
        t = next((t for t in todo if not {f["table"] for f in t.get("foreign-key", [])} & left - {t["name"]}), todo[0]) if first else todo[0]
        todo.remove(t)
        me, fks, notes = t["name"], [], list(t.get("notes", []))
        for f in t.get("foreign-key", []):
            if f["table"] not in own and f["table"] in keys:
                key = next((k for k in keys[f["table"]] if sorted(k) == sorted(f["target"])), None)
                if key is None:
                    notes.append(f"the foreign key to {f['table']} is left out: its target is no key")
                    continue
                pairs = dict(zip(f["target"], f["columns"]))
                f = {**f, "target": key, "columns": [pairs[k] for k in key]}
            if first and f["table"] in left - {me}:
                notes.append(f"the foreign key to {f['table']} is left out: it closes a circle")
                continue
            cols = [c for c in t["columns"] if c["name"] in f["columns"]]
            needed = [c for c in cols if c.get("required") or c["name"] in t.get("primary-key", [])]
            for k in ("on-delete", "on-update"):
                act, can, on, paths = (f.get(k) or "").replace(" ", "-"), K[k.replace("-", "_")], k.replace("-", " "), reach[k]
                refused = {"identity": any(c.get("identity") for c in cols), "set-null: required": act == "set-null" and needed,
                           "set-default: required without default": act == "set-default" and any(c.get("default") is None and not c.get("default-by") for c in needed)}
                if act in can and any(refused[x] for x in K.get("on_delete_not_on", [])):
                    notes.append(f"no {on} {f[k]} from {f['table']}: the database does not allow it for these columns")
                    f, act = {**f, k: ""}, ""
                if K.get("one_cascade_path") and act in can:
                    above, below = [n for n, to in paths.items() if f["table"] in to], paths.get(me, {me})
                    if any(paths[n] & below for n in above):
                        notes.append(f"no {on} {f[k]} from {f['table']}: the database allows one path")
                        f = {**f, k: ""}
                    else:
                        for n in above:
                            paths[n] = paths[n] | below
            fks.append(f)
        done.append({**t, "foreign-key": fks, "notes": notes})
    return done


def in_db(x):
    """The name of a table or a column in the database."""
    return x.get("sql-name") or x["name"]


def full_name(t, db, schemas):
    """The name of a table in SQL, with its schema when they are asked for."""
    s = quote(in_db(t), db)
    return f"{quote(t['schema'], db)}.{s}" if in_schema(t, db, schemas) else s


def in_schema(t, db, schemas):
    return bool(schemas and t.get("schema") and "schemas" in RULES[db])


# the kinds of own_types
KINDS = {**dict.fromkeys(("byte", "short", "int", "long", "decimal", "double"), "number"), "string": "text", "date": "date", "datetime": "datetime"}


def check(c, t, db, sql, needed, notes):
    """The condition of the CHECK of a column, or None. What cannot be checked is reported."""
    d, name, n, limits = RULES[db], quote(in_db(c), db), c["name"], c.get("limits", {})
    b, _, _, array = parse_type(c["type"])
    left = lambda keys, why: notes.append(f"{n}: {', '.join(keys)} not checked: {why}") if keys else None
    keys = (["enum"] if c.get("enum") else []) + [k for k in ("min", "max", "len-min", "len-max") if k in limits]
    left(["pattern"] if "pattern" in limits else [], "every database has its own regular expressions")
    not_on = d["keys"].get("check_not_on", [])
    actions = {f"{k} {f[k].replace(' ', '-')}" for f in t.get("foreign-key", []) if n in f["columns"] for k in ("on-delete", "on-update") if f.get(k) and f[k].replace(" ", "-") in d["keys"][k.replace("-", "_")]}
    if array:
        return left(keys, "the column is an array")
    own = c.get("sql-type")
    if own and not re.fullmatch(d["own_types"].get(KINDS.get(b), "(?!)"), own.lower()):
        return left(keys, "the type is written for this database")
    if c.get("identity") and "identity" in not_on:
        return left(keys, "the database numbers the column")
    if actions & set(not_on):
        return left(keys, "a foreign key changes the column")
    parts, bounds, lengths = [], [k for k in keys if k in ("min", "max")], [k for k in keys if k.startswith("len")]
    if c.get("enum"):
        parts.append(f"{name} in ({', '.join(value(v, c, db) if b in INT else text(v, db) for v in c['enum'])})")
    if "separator" in c:
        left(bounds + lengths, "they are for the parts of a value")
        bounds = lengths = []
    if bounds and "parse-as" in c:
        left(bounds, f"the column is a text, not a {c['parse-as']}")
    elif bounds and kept_as_text(c, db):
        left(bounds, "the database keeps the values as text")
    else:
        for k in bounds:
            try:
                v = value(limits[k], c, db)
            except DdlError:
                left([k], f"the database has no {limits[k]}")
                continue
            parts.append(f"{name} {'>=' if k == 'min' else '<='} " + (f"cast({v} as {sql})" if b == "float" else v))
    if lengths and b != "string":
        left(lengths, "the column is no text in the database")
    elif lengths and re.fullmatch(d["length"].get("not_on", "$."), sql):
        left(lengths, "the database does not count the characters of a long text")
    else:
        parts += [f"{d['length']['sql'].format(name=name)} {'>=' if k == 'len-min' else '<='} {int(limits[k])}" for k in lengths]
    if not parts:
        return None
    x = " and ".join(parts)
    return f"{name} is null or ({x})" if d["keys"].get("check_null") and not needed else x


def create(t, db, schemas=False):
    d, notes, Q = RULES[db], [], lambda n: quote(n, db)
    K, C, table = d["keys"], d["comments"], full_name(t, db, schemas)
    schema = in_schema(t, db, schemas)
    names_in_db = [in_db(c) for c in t["columns"]]
    if twice := next((n for i, n in enumerate(names_in_db) if n in names_in_db[:i]), None):
        raise DdlError(f"{t['name']}: two columns are called {twice} in the database")
    before, lines, after, last = [], [], [], []
    pk, unique, index, fks = t.get("primary-key", []), t.get("unique", []), t.get("index", []), t.get("foreign-key", [])
    notes += t.get("notes", [])
    if t.get("schema") and not schema:
        notes.append(f"schema {t['schema']} is not used: the table goes where the connection points")
    keyed = {*pk, *(c for x in [*unique, *index, *(f["columns"] for f in fks)] for c in x)}
    by_name = {c["name"]: c for c in t["columns"]}
    is_key = lambda c: c["name"] in keyed or bool(c.get("enum"))
    sql = {c["name"]: sqltype(c, db, [], is_key(c)) for c in t["columns"]}

    def fits(cs):
        if any(re.fullmatch(K.get("not_in_keys", "$."), sql[c]) for c in cs):
            notes.append(f"a key on {','.join(cs)} is left out: its type cannot be in a key")
            return False
        if "max_bytes" in K:
            size = lambda s: int(m[2]) * (K["max_bytes"]["character"] if m[1].endswith("char") else 1) if (m := re.match(r"(var(?:char|binary)|char|binary)\((\d+)\)", s)) else 8
            if sum(size(sql[c]) for c in cs) > K["max_bytes"]["total"]:
                notes.append(f"a key on {','.join(cs)} is left out: it is longer than {K['max_bytes']['total']} bytes")
                return False
        return True
    pk = pk if not pk or fits(pk) else []
    unique, index, fks = [u for u in unique if fits(u)], [x for x in index if fits(x)], [f for f in fks if fits(f["columns"])]
    unique = [u for i, u in enumerate(unique) if u != pk and u not in unique[:i]]
    if K.get("one_index_per_columns"):
        index = [x for i, x in enumerate(index) if x != pk and x not in unique and x not in index[:i]]
    names = lambda cs: ", ".join(Q(in_db(by_name[c])) for c in cs)
    pk_done, extra = False, []
    schema_text = text(t["schema"] if schema else d.get("schemas", {}).get("default", ""), db)
    for c in t["columns"]:
        n, name = c["name"], Q(in_db(c))
        ty = sqltype(c, db, notes, is_key(c))
        if c.get("identity"):
            ty = d["identity"].get("types", {}).get(ty, ty)
        filled = {"table": table, "name": name, "type": ty, "table_text": text(in_db(t), db), "name_text": text(in_db(c), db), "schema_text": schema_text}
        needed = c.get("required") or n in t.get("primary-key", [])
        if "not_null" in d and not needed and not ty.startswith(d["not_null"]["except"]):
            ty = d["not_null"]["nullable"].replace("{type}", ty)
        line = f"{name} {ty}"
        if c.get("identity"):
            i = d["identity"]
            if "column" not in i or (i.get("only_primary_key") and pk != [n]):
                notes.append(f"{n}: {i.get('note', 'no numbering of new records outside the primary key')}")
            else:
                seq = (Q(t["schema"]) + "." if schema else "") + Q(short(f"seq_{t['name']}_{n}"))
                filled |= {"sequence": seq, "sequence_text": text(seq, db)}
                start = f" start with {t['start'][n]}" if n in t.get("start", {}) else ""
                before += [x.format(**filled) + (start if x.startswith("create sequence") else "") for x in i.get("before", [])]
                line = i["column"].format(**filled)
                pk_done |= bool(i.get("only_primary_key"))
                after += [x.format(**filled) for x in i.get("after_data", []) if "identity_insert" not in x]
                if "key" in i and not any(k and k[0] == n for k in [pk, *unique]):
                    extra.append(i["key"].format(**filled))
                if "note" in i and not start:
                    notes.append(f"{n}: {i['note']}")
        x = None
        if c.get("default-by"):
            x = d["default_by"].get(c["default-by"])
            if x is None:
                notes.append(f"{n}: no default for {c['default-by']}")
            else:
                m = re.search(r"\((\d)\)", ty)
                x = x.replace("{fraction}", m[1] if m else "0")
        elif c.get("default") is not None:
            x = value(c["default"], c, db)
            if re.match(d.get("default_in_parentheses", "$."), ty):
                x = f"({x})"
        if x is not None:
            line += f" default {x}"
        if needed and "not_null" not in d and not (pk_done and pk == [n]):
            line += " not null"
        if c.get("description"):
            if "in_column" in C:
                line += C["in_column"].format(text=text(c["description"], db))
            elif "column" in C:
                after.append(C["column"].format(**filled, text=text(c["description"], db)))
            else:
                notes.append(C["note"])
        if checked := check(c, t, db, sql[n], needed, notes):
            if K["check"] == "in_table":
                line += (f" constraint {Q(short('ck_' + t['name'] + '_' + n))}" if K.get("check_named") else "") + f" check ({checked})"
            else:
                after.append(f"alter table {table} add constraint {Q(short('ck_' + t['name'] + '_' + n))} check ({checked})")
        lines.append(line)
    lines += extra
    if pk and K["primary_key"] == "none":
        notes.append("the primary key is not checked")
    elif pk and not pk_done:
        lines.append(f"primary key ({names(pk)})")
    for n, u in enumerate(unique):
        if K["unique"] == "none":
            notes.append("no unique keys")
        elif K["unique"] == "ok" or all(by_name[c].get("required") or c in pk for c in u):
            lines.append(f"unique ({names(u)})")
        else:   # nulls would count as equal
            after.append(f"create unique index {Q(short('uq_' + t['name'] + '_' + str(n)))} on {table} ({names(u)}) where " + " and ".join(f"{Q(in_db(by_name[c]))} is not null" for c in u))
    for n, x in enumerate(index):
        if K["index"] == "none":
            notes.append("no indexes")
        else:
            after.append(f"create index {Q(short('ix_' + t['name'] + '_' + str(n)))} on {table} ({names(x)})")
    for n, f in enumerate(fks):
        if K["foreign_key"] == "none":
            notes.append("no foreign keys")
            continue
        to = f.get("to") or {"name": f["table"]}
        q = f"foreign key ({names(f['columns'])}) references {full_name(to, db, schemas)} ({', '.join(Q(to.get('columns', {}).get(c, c)) for c in f['target'])})"
        for k in ("on-delete", "on-update"):
            act = f.get(k) or ""
            if act and act != "no action":
                if act.replace(" ", "-") in K[k.replace("-", "_")]:
                    q += f" {k.replace('-', ' ')} {act}"
                else:
                    notes.append(f"no {k.replace('-', ' ')} {act}")
        if K["foreign_key"].startswith("in_table"):
            lines.append(q)
        else:
            own = f"constraint {Q(short('fk_' + t['name'] + '_' + str(n)))} " if K.get("foreign_key_named") else ""
            last.append(f"alter table {table} add {own}{q}")
    end = d.get("after_table", "").replace("{key}", f"({names(pk)})" if pk else "tuple()")
    if t.get("description"):
        if "in_table" in C:
            end += C["in_table"].format(text=text(t["description"], db))
        elif "table" in C:
            after.append(C["table"].format(table=table, table_text=text(in_db(t), db), schema_text=schema_text, text=text(t["description"], db)))
        else:
            notes.append(C["note"])
    return before + [f"create table {table} (\n  " + ",\n  ".join(lines) + "\n)" + end], after + last, sorted(set(notes))


def tables(doc: Doc, dialect: str) -> list[dict]:
    """The tables of a file as dicts for create(): columns in the order of the data."""
    out = []
    for t in doc.tables:
        if t.name is None:
            raise DdlError(f"table {t.position} has no name: write # table name=…")
        out.append(table(t, dialect))
    to = {t["name"]: {"name": t["name"], "sql-name": t["sql-name"], "schema": t["schema"], "columns": {c["name"]: in_db(c) for c in t["columns"]}} for t in out}
    for t in out:
        for f in t["foreign-key"]:
            f["to"] = to[f["table"]]
    return out


def table(t: Table, dialect: str) -> dict:
    at = {id(a): p for p, a in t.by_pos.items()}
    cols, notes = [], []
    for a in t.columns.values():
        c = {k: v for k, v in a.items() if k not in ("required", "unsigned", "identity", "unique", "enum")}
        c["name"], c["position"] = a.get("name") or f"column_{a['index']}", at.get(id(a), 1 << 30)
        if "type" not in a or type_of(a) is None:
            c["type"] = "string"
            notes.append(f"{c['name']}: no type: taken for a text")
        if a.get("escape") == "backslash" and "default" in a:
            c["default"] = unescape(a["default"])
        for k in ("required", "unsigned", "identity", "unique"):
            c[k] = a.get(k) == "1"
        if "enum" in a:
            c["enum"] = a["enum"].split("|")
        c["limits"] = t.limits.get(c["name"], {})
        c["sql-type"] = own_type(a, dialect)
        cols.append(c)
    known = {c["position"] for c in cols}
    for p in range(t.width or 0):
        if p not in known:
            name = (t.header_cells or [])[p] if t.header_cells else ""
            cols.append({"name": name or f"column_{p}", "type": "string", "position": p})
            notes.append(f"{cols[-1]['name']}: not described: taken for a text")
    cols.sort(key=lambda c: c["position"])
    return {"name": t.name, "sql-name": t.keys.get("sql-name"), "schema": t.keys.get("schema"), "description": t.keys.get("description"), "primary-key": t.primary_key or [], "columns": cols, "notes": notes,
            "unique": t.unique + [[c["name"]] for c in cols if c.get("unique")], "index": t.index,
            "foreign-key": [{"columns": f["columns"], "table": f["table"], "target": f["target"], "on-delete": f.get("on_delete", "").replace("-", " "), "on-update": f.get("on_update", "").replace("-", " ")} for f in t.foreign_keys]}


def start(t: Table, position: int) -> int:
    """The number for the next record."""
    return max([int(v) for r in t.records if position < len(r) and (v := r[position]) is not None and re.fullmatch("-?[0-9]+", v)], default=0) + 1


def matches(written: str, target: str) -> bool:
    """Is SQL written for this dialect meant for this target? postgres-17 is for postgres, postgres-17 and postgres-17-1."""
    return all(a == b for a, b in zip(written.split("-"), target.split("-")))


def own_type(attrs: dict, target: str) -> str | None:
    """The type a column has of its own in this database: the closest version counts, then the shortest, then the last."""
    best, found = (0, 0), None
    for k, v in attrs.items():
        dialect = k.removeprefix(SQL_TYPE)
        if dialect == k or not is_dialect(dialect) or not matches(dialect, target):
            continue
        n = len(dialect.split("-"))
        rank = min(n, len(target.split("-"))), -n
        if found is None or rank >= best:
            best, found = rank, v.strip(" ")
    return found


def check_target(dialect: str) -> None:
    if not is_dialect(dialect):
        raise DdlError(f"{dialect} is no SQL dialect: write it like postgres or mysql-8-4")


def sql_for(doc: Doc, dialect: str, keyword: str | None = None) -> list[str]:
    """The SQL written in the file for a database, in the order to run it: sql-pre-data, sql-post-data, then the queries
    of sql-dql, which are no part of loading. `keyword`: only these lines. It is never run here."""
    check_target(dialect)
    kinds = [keyword] if keyword else ["sql-pre-data", "sql-post-data", "sql-dql"]
    return [statement(doc, s) for k in kinds for s in doc.sql if s["keyword"] == k and matches(s["dialect"], dialect)]


def statement(doc: Doc, s: dict) -> str:
    """The SQL of a sql- line, or of the script it names."""
    if "statement" in s:
        return s["statement"]
    raw = doc.open(s["reference"]) if doc.open else None
    if raw is None:
        raise DdlError(f"line {s['line']}: the script {s['reference']} cannot be read")
    try:
        return raw.decode("utf-8-sig").strip()
    except UnicodeDecodeError:
        raise DdlError(f"line {s['line']}: the script {s['reference']} is not UTF-8") from None


def script(doc: Doc, dialect: str, schemas: bool = False) -> Script:
    """Everything that makes the tables of a file in a database. It only writes SQL; it never runs any.
    `schemas`: put each table in its schema=, and make the schemas that are not there."""
    check_target(dialect)
    db = dialect.partition("-")[0]
    if db not in RULES:
        raise DdlError(f"no rules for {dialect}; there are rules for {', '.join(RULES)}")
    out, own, extra = Script(dialect, schemas=schemas), {}, []
    for s in doc.sql:
        if s["keyword"] == "sql-dql" or not matches(s["dialect"], dialect):
            continue
        sql = statement(doc, s).rstrip("; \n")
        if s["keyword"] == "sql-post-data":
            extra.append(sql)
        elif s["table"] is not None and re.match(r"create\s+table\b", sql, re.I):
            own.setdefault(s["table"], []).append(sql)
        else:
            out.before.append(sql)
    names = {t.position: t.name for t in doc.tables}
    made = {names[p]: sql for p, sql in own.items() if names[p] is not None}
    todo = [t for t in doc.tables if t.position not in own]
    if any(t.name is None for t in todo):
        raise DdlError("a table without a name: write # table name=…")
    foreign, there, made_in = [], set(), []
    read = {t.name: t for t in doc.tables}
    for t in ordered(tables(doc, dialect) if all(names.values()) else [table(t, dialect) for t in todo], db, made, schemas):
        out.order.append(t["name"])
        if t["name"] in made:
            out.before += made.pop(t["name"])
            out.notes.append(f"{t['name']}: made by the SQL in the file")
            continue
        if (place := (t["schema"] if in_schema(t, db, schemas) else None, in_db(t))) in there:
            raise DdlError(f"two tables are called {place[1]} in the database" + ("" if schemas or not t["schema"] else "; they may be in different schemas: ask for schemas"))
        there.add(place)
        if place[0] and place[0] not in made_in:
            made_in.append(place[0])
            how = RULES[db]["schemas"]
            if "create" in how:
                out.before.append(how["create"].format(schema=quote(place[0], db), schema_text=text(place[0], db), schema_name_text=text(quote(place[0], db), db)))
            if "note" in how:
                out.notes.append(f"{place[0]}: {how['note']}")
        t["start"] = {c["name"]: start(read[t["name"]], c["position"]) for c in t["columns"] if c.get("identity") and read[t["name"]].read}
        before, after, notes = create(t, db, schemas)
        out.before += before
        for q in after:
            (foreign if re.match(r"alter table .* add (constraint .* )?foreign key ", q) else out.after).append(q)
        out.notes += [f"{t['name']}: {n}" for n in notes]
    for p, sql in own.items():   # tables without a name
        if names[p] is None:
            out.before += sql
    out.after += foreign + extra
    out.notes += RULES[db].get("warnings", [])
    return out


ROWS, SIZE = 500, 500_000
"""Records, and bytes, of one INSERT."""

# moments are written in UTC without saying so; a 0 stays a 0 in a numbered column; 0000-00-00 comes back as it was
SESSION = dict.fromkeys(("mysql", "mariadb"), ("set time_zone = '+00:00'", "set sql_mode = 'STRICT_ALL_TABLES,NO_AUTO_VALUE_ON_ZERO'"))
"""Statements that make the connection read the values as they are written."""


def statements(doc: Doc, s: Script) -> Iterator[str]:
    """All the SQL that makes the tables and fills them, in the order to run it: one statement at a time, without the semicolon.
    A script of the file comes as one, with several statements in it."""
    db = s.dialect.partition("-")[0]
    described = {t["name"]: t for t in tables(doc, s.dialect)}   # refuses a table without a name before anything is made
    yield from SESSION.get(db, ())
    yield from s.before
    for n in s.order:
        t, columns = doc.table(n), described[n]["columns"]
        if not t.read:
            raise DdlError(f"{n}: the data in {t.reference} cannot be read")
        if not t.records:
            continue
        full = full_name(described[n], db, s.schemas)
        at = [(c["position"], c) for c in columns if c["position"] < (t.width or 0)]
        own = [q.format(table=full) for k in ("before_data", "after_data") for q in RULES[db]["identity"].get(k, []) if "identity_insert" in q] if any(c.get("identity") for _, c in at) else []
        yield from own[:1]
        head = f"insert into {full} ({', '.join(quote(in_db(c), db) for _, c in at)}) values\n"
        first = RULES[db]["keys"]["foreign_key"] == "in_table, target first"
        for records in _levels(t) if first else [t.records]:
            part, size = [], len(head.encode())
            for r in records:
                row = "(" + ", ".join([value(r[p], c, db) for p, c in at]) + ")"
                length = len(row.encode())
                if part and (len(part) == ROWS or size + length > SIZE):
                    yield head + ",\n".join(part)
                    part, size = [], len(head.encode())
                size += length + (2 if part else 0)   # and a comma with a line break
                part.append(row)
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
