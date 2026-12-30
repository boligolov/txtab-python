"""What the fixtures of fixtures/sql and fixtures/write ask for. The specification makes its expected files with it."""

import pathlib

import txtab
from txtab import ddl
from txtab.write import NewTable, WriteError, write_tables


def sql(path: pathlib.Path, dialect: str, schemas: bool = False):
    """-> the bytes of the .sql file, None when the tables cannot be made; and whether anything was reported"""
    try:
        s = ddl.script(txtab.load(path), dialect, schemas)
    except ddl.DdlError:
        return None, False
    text = "".join(q + ";\n" for q in s.before) + "-- data\n" + "".join(q + ";\n" for q in s.after)
    return text.encode("utf-8"), len(s.notes) > len(ddl.RULES[dialect].get("warnings", []))


def written(e: dict, path: pathlib.Path):
    """-> the bytes of the file, None when it is refused"""
    try:
        return new(e) if e["id"].startswith("new/") else changed(e, path)
    except (WriteError, ValueError):
        return None


def new(e: dict) -> bytes:
    import io
    out = io.StringIO()
    write_tables(out, [NewTable(t["name"], [dict(c) for c in t["columns"]], lambda t=t: t["rows"], dict(t.get("keys", [])), t.get("lines", [])) for t in e["tables"]], e["lines"])
    return out.getvalue().encode("utf-8")


def changed(e: dict, path: pathlib.Path) -> bytes:
    f = txtab.Editor(path.read_bytes(), str(path.parent))
    for x in e["edits"]:
        t = f.tables[x["table"]]
        at = lambda c: int(c) if c.isdigit() else c
        if "order" in x:
            t.rows[:] = [t.rows[i] for i in x["order"]]
        elif "remove" in x:
            del t.rows[x["remove"]]
        elif "add" in x:
            t.add({at(c): v for c, v in x["add"].items()}, x["at"])
        elif "set" in x:
            for c, v in x["set"].items():
                t.rows[x["row"]][at(c)] = v
        elif "column" in x:
            t.set_column(x["column"], **dict(x["keys"]))
        else:
            t.set(**dict(x["keys"]))
    return f.bytes()
