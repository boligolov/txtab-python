"""A description as a page of Markdown: what the tables hold, for people."""

from __future__ import annotations

from .parse import Doc, Table, name_of

META = {"source": "Source", "comment": "About", "grain": "One row is", "as-of": "As of", "exported": "Exported", "created": "Written",
        "author": "Author", "license": "License", "tool": "Tool", "tags": "Tags"}


def text(s: str) -> str:
    """A text from the file, so that Markdown and HTML show it as it is."""
    for c in "\\`*_[]<>|#":
        s = s.replace(c, "\\" + c)
    return " ".join(s.replace("&", "&amp;").split())


def code(s: str) -> str:
    """A value or a name in a code span."""
    s = s.replace("\n", "\\n").replace("\r", "\\r").replace("|", "\\|")
    fence = "`"
    while fence in s:
        fence += "`"
    return f"{fence} {s} {fence}" if "`" in s or s != s.strip() or not s else f"`{s}`"


def grid(head: list[str], rows: list[list[str]]) -> list[str]:
    """A table without the columns that are empty everywhere."""
    keep = [i for i in range(len(head)) if any(r[i] for r in rows)]
    line = lambda cells: "| " + " | ".join(cells[i] for i in keep) + " |"
    return [line(head), "|" + " --- |" * len(keep), *map(line, rows), ""]


def meta(m: dict[str, str]) -> list[str]:
    rows = [f"- {META.get(k, text(k))}: {text(v)}" if v else f"- {META.get(k, text(k))}" for k, v in m.items()]
    return [*rows, ""] if rows else []


def notes(found: list[dict], primary_key: list[str]) -> list[str]:
    out = []
    for n in found:
        at = []
        if n.get("key"):
            at.append(", ".join(f"{code(k)} = {code(v)}" for k, v in zip(primary_key or [""] * len(n["key"]), n["key"])))
        elif isinstance(n["row"], int):
            at.append(f"record {n['row'] + 1}")
        if n["col"]:
            at.append(code(n["col"]))
        by = ", ".join(text(n[k]) for k in ("author", "created") if n.get(k))
        out.append(f"- {', '.join(at)}{': ' if at else ''}{text(n['text'])}{f' ({by})' if by else ''}")
    return [*out, ""] if out else []


def rules(a: dict, keys: set[str]) -> str:
    """What the values may be."""
    out = []
    if a.get("name") in keys:
        out.append("primary key")
    elif a.get("required") == "1":
        out.append("required")
    if a.get("unique") == "1":
        out.append("unique")
    if a.get("identity") == "1":
        out.append("numbered by the database")
    if "enum" in a:
        out.append("one of " + ", ".join(code(v) for v in a["enum"].split("|")))
    for k, words in (("min", "from"), ("max", "to"), ("len-min", "length from"), ("len-max", "length to"), ("pattern", "matches"), ("default", "default"),
                     ("default-by", "default"), ("codelist", "codes of")):
        if k in a:
            out.append(f"{words} {code(a[k])}")
    if "references" in a:
        out.append(f"refers to {code(a['references'])}")
    return ", ".join(out)


def unit(u: str) -> str:
    return f"see {code(u[1:])}" if u.startswith("@") else text(u)


def table(doc: Doc, t: Table) -> list[str]:
    out = [f"## {text(t.label)}", ""]
    if t.keys.get("description"):
        out += [text(t.keys["description"]), ""]
    if not t.implicit:   # else it is the file's, and is there already
        out += meta(t.meta)
    count = len(t.records) if t.read else t.rows
    facts = [f"{count} {'record' if count == 1 else 'records'}"] if count is not None else []
    if t.reference:
        facts.append(f"in {code(t.reference)}")
    if facts:
        out += [", ".join(facts) + ".", ""]
    found = {id(a): p for p, a in t.by_pos.items()}
    rows = [(found.get(id(a), 1 << 30), a) for a in t.columns.values()]
    rows += [(p, {"name": h or f"column {p}"}) for p, h in enumerate(t.header_cells or []) if p not in t.by_pos]
    rows.sort(key=lambda x: x[0])
    if rows:
        keys = set(t.primary_key or [])
        out += grid(["Column", "Title", "Type", "Unit", "Values", "Description"], [
            [code(name_of(a)), text(a.get("title", "")), code(a["type"] + (" unsigned" if a.get("unsigned") == "1" else "")) if "type" in a else "",
             unit(a.get("unit", "")), rules(a, keys), text(a.get("description", ""))] for _, a in rows])
    for col, labels in t.labels.items():
        out += [f"Values of {code(col)}:", "", *grid(["Value", "Meaning"], [[code(v), text(x)] for v, x in labels.items()])]
    names = lambda cs: ", ".join(map(code, cs))
    keys_ = [f"- Primary key: {names(t.primary_key)}"] if t.primary_key else []
    keys_ += [f"- Unique: {names(u)}" for u in t.unique]
    keys_ += [f"- {names(f['columns'])} → {code(f['table'])} ({names(f['target'])})" + "".join(f", {k.replace('_', ' ')}: {f[k]}" for k in ("on_delete", "on_update") if k in f) for f in t.foreign_keys]
    out += [*keys_, ""] if keys_ else []
    mine = notes([n for n in doc.notes if n["table"] == t.position], t.primary_key or [])
    out += ["### Notes", "", *mine] if mine else []
    return out + sql(doc, t.position, "###")


def sql(doc: Doc, position, level: str) -> list[str]:
    out = []
    for s in doc.sql:
        if s["table"] != position or s["keyword"] != "sql-dql":
            continue
        body = s.get("statement") or f"-- see {s['reference']}"
        fence = "```" if "```" not in body else "````"
        out += [f"{fence}sql", f"-- {s['dialect']}", body, fence, ""]
    return [f"{level} Queries", "", *out] if out else []


def markdown(doc: Doc, title: str) -> str:
    """The description of a file that was read (doc.ok) as Markdown."""
    out = [f"# {text(title)}", "", *meta(doc.meta), *notes([n for n in doc.notes if n["table"] is None], []), *sql(doc, None, "##")]
    for t in doc.tables:
        out += table(doc, t)
    return "\n".join(out).rstrip("\n") + "\n"
