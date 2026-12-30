"""The extensions of Text Tables 1 on top of the core reader: constraints, formats, analytics, sizes, links, archive.

The rules come from data/extensions.json. An extension reports, and adds Table.parsed, Table.links and Table.aggregates;
it never changes the records.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterable
from decimal import Decimal
from urllib.parse import quote

from .errors import EXTENSIONS as EXT, Fail
from .parse import CUSTOM, KINDS, NOTE_TOKEN, VOCAB, Doc, name_of, split_line, type_of

NUM = {"byte", "short", "int", "long", "decimal", "float", "double"}
TIMES = {"date", "time", "datetime", "datetimetz"}
ISO_TIME = r"([0-9]{2}):([0-9]{2})(?::([0-9]{2})(?:\.([0-9]+))?)?(Z|[+-][0-9]{2}:[0-9]{2})?"
TOKENS = EXT["formats"]["tokens"]
TOKEN = re.compile("'[^']*'|" + "|".join(sorted(TOKENS, key=len, reverse=True)) + "|.", re.S)


def zone(s):
    if s is None:
        return None
    if s == "Z":
        return dt.timezone.utc
    return dt.timezone((1 if s[0] == "+" else -1) * dt.timedelta(hours=int(s[1:3]), minutes=int(s[4:6])))


def base(a):
    """Name of the column's type for extensions: without size; "unsigned int"; None for an array or no type."""
    t = type_of(a)
    if t is None or t[2]:
        return None
    return "unsigned " + t[0] if a.get("unsigned") == "1" and "unsigned_max" in VOCAB["types"][t[0]] else t[0]


def plain(typ):
    return typ and typ.removeprefix("unsigned ")


def value_of(typ, s):
    """A text in core notation as a comparable value, or None when it does not fit the type."""
    unsigned, typ = typ != plain(typ), plain(typ)
    if typ in NUM:
        t = VOCAB["types"][typ]
        if not re.fullmatch(t["pattern"], s):
            return None
        v = Decimal(s)
        if "min" in t:
            return v if (0 if unsigned else int(t["min"])) <= v <= int(t["unsigned_max" if unsigned else "max"]) else None
        return v
    try:
        if typ == "date":
            return dt.date.fromisoformat(s) if re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}", s) else None
        date, _, time = s.partition("T") if typ.startswith("datetime") else ("2000-01-01", "", s)
        m = re.fullmatch(ISO_TIME, time)
        if not m or (m[5] is not None) != (typ == "datetimetz"):
            return None
        if not re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}", date):
            return None
        d = dt.date.fromisoformat(date)
        return dt.datetime(d.year, d.month, d.day, int(m[1]), int(m[2]), int(m[3] or 0),
                           int(((m[4] or "") + "000000")[:6]), zone(m[5]))
    except ValueError:
        return None


def nan(v):
    return isinstance(v, Decimal) and v.is_nan()


def compile_format(typ, f):
    """-> (regex, parts) or None."""
    toks, parts, rx = TOKEN.findall(f), [], []
    for i, t in enumerate(toks):
        if t in TOKENS:
            nxt = toks[i + 1] if i + 1 < len(toks) else ""
            if t in ("M", "d", "H", "h") and (nxt[:1].isdigit() or (nxt in TOKENS and nxt not in ("a", "XXX")) or nxt[1:2].isdigit()):
                return None
            parts.append(TOKENS[t]["part"])
            rx.append(f"({TOKENS[t]['pattern']})")
        else:
            rx.append(re.escape("'" if t == "''" else t[1:-1] if t[0] == "'" else t))
    p = set(parts)
    day, clock = {"year", "month", "day"}, {"hour", "minute"}
    need = {"date": day, "time": clock, "datetime": day | clock, "datetimetz": day | clock | {"offset"}}[typ]
    more = set() if typ == "date" else {"second", "millisecond", "half"}
    twelve = any(t in ("hh", "h") for t in toks)
    if len(p) != len(parts) or not need <= p <= need | more or ("half" in p) != twelve or ("millisecond" in p and "second" not in p):
        return None
    return re.compile("".join(rx)), parts, "yy" in toks


def parser(a):
    """Function text -> core notation or None for a column's formats keys; the string 'invalid' when they make no sense."""
    keys = EXT["formats"]["column"]
    mine = {k: a[k] for k in keys if k in a and k != "example"}
    if not mine:
        return None
    typ = a.get("parse-as")
    for k, v in mine.items():
        d = keys[k]
        if not fits_ext("formats", d["kind"], v) or ("only_with" in d and d["only_with"] not in a) or ("types" in d and typ not in d["types"]):
            return "invalid"
    if a.get("type", "string") != "string":
        return "invalid"
    if typ is None:
        return lambda s: s
    if typ in TIMES:
        if "format" not in a:
            return lambda s: s if value_of(typ, s) is not None else None
        c = compile_format(typ, a["format"])
        if c is None:
            return "invalid"
        return lambda s: read_time(typ, c, s)
    dec, grp = a.get("decimal-mark", keys["decimal-mark"]["default"]), a.get("group-mark")
    if dec == grp:
        return "invalid"

    def number(s):
        head, mark, tail = s.partition(dec)
        if mark and typ in ("byte", "short", "int", "long"):
            return None
        if dec != "." and "." in head.replace(grp or "", "") + tail:
            return None
        if grp:
            head = re.sub("(?<=[0-9])" + ("[ \u00a0\u202f]" if grp == " " else re.escape(grp)) + "(?=[0-9])", "", head)
        s = head + ("." if mark else "") + tail
        return s if value_of(typ, s) is not None else None
    return number


def read_time(typ, c, s):
    rx, parts, short = c
    m = rx.fullmatch(s)
    if not m:
        return None
    g = dict(zip(parts, m.groups()))
    out = ""
    if typ != "time":
        y = int(g["year"])
        y += (1900 if y >= 70 else 2000) if short else 0
        out = f"{y:04}-{int(g['month']):02}-{int(g['day']):02}"
    if typ != "date":
        h = int(g["hour"])
        if "half" in g:
            if not 1 <= h <= 12:
                return None
            h = h % 12 + (12 if g["half"].lower() == "pm" else 0)
        out += ("T" if out else "") + f"{h:02}:{g['minute']}:{g.get('second', '00')}"
        out += ("." + g["millisecond"] if "millisecond" in g else "") + g.get("offset", "")
    return out if value_of(typ, out) is not None else None


def fits_ext(ext, kind, v):
    k = EXT[ext]["kinds"].get(kind) or KINDS[kind]
    if "one_of" in k:
        return v in k["one_of"]
    return "pattern" not in k or re.fullmatch(k["pattern"], v) is not None


def apply(doc: Doc, names: Iterable[str]) -> None:
    """Checks and results of the extensions for a file that was read."""
    if doc.tables:
        for kw, _, line in doc.ext_lines:
            doc.report("link-unresolved" if kw == "link" else "agg-misplaced", line, kw)
    for t in doc.tables:
        cols = []
        if "links" in names:
            links(doc, t)
        for a in t.columns.values():
            pos = next((p for p, b in t.by_pos.items() if b is a), None)
            if pos is not None and (t.width is None or pos >= t.width):
                pos = None
            vals = [r[pos] for r in t.records] if pos is not None and t.read else None
            typ, sep, conv = base(a), None, None
            if "formats" in names:
                conv = parser(a)
                if conv == "invalid":
                    doc.report("format-invalid", a.line, name_of(a))
                    conv = None
                elif conv:
                    typ, sep = a.get("parse-as", typ), a.get("separator")
            if conv and "parse-as" in a and vals is not None:
                vals = [v or None for v in vals]  # an empty value is not parsed
            split = (lambda v, sep=sep: v.split(sep)) if sep else (lambda v: [v])
            if conv and vals is not None:
                got = [None if v is None else [conv(x) for x in split(v)] for v in vals]
                wrong = next((v for g, v in zip(got, vals) if g and None in g), None)
                if wrong is not None:
                    doc.report("format-mismatch", a.line, f"{name_of(a)} has {wrong!r}")
                t.parsed[name_of(a)] = [g if g is None or sep else g[0] for g in got]
            read1 = (lambda x, typ=typ, conv=conv: None if (y := conv(x) if conv else x) is None else value_of(typ, y))
            cols.append((pos, a, typ, vals, split, read1))
        if "sizes" in names:
            sizes(doc, t, cols)
        if "constraints" in names:
            for c in cols:
                if ok := constraints(doc, c):
                    t.limits[name_of(c[1])] = {k: c[1][k] for k in ok}
        if "analytics" in names:
            analytics(doc, t, cols)


PLACE = re.compile(r"\{\{|\{([^{}]+)\}")
LINK_URL = EXT["links"]["kinds"]["link-url"]["pattern"]


def position(t, col):
    """Position of the column that col= of a note or a placeholder names; None: bound to nothing; KeyError: no such column."""
    if col in t.bindings:
        return t.bindings[col]
    if t.header and col in (t.header_cells or []):
        return t.header_cells.index(col)
    if not t.header and re.fullmatch("[0-9]+", col) and int(col) < (t.width or 0):
        return int(col)
    raise KeyError(col)


def link_line(payload):
    """-> (keys, URL, number of repeated keys)"""
    keys, again, s = {}, 0, payload.strip(" ")
    while m := NOTE_TOKEN.match(s):
        k, v = m[1], m[2]
        if k not in EXT["links"]["lines"]["link"]["keys"] and not k.startswith(CUSTOM):
            break
        v = v[1:-1].replace('""', '"') if v[:1] == '"' else v
        if k == "key":
            keys.setdefault(k, []).append(v)
        else:
            again += k in keys and not k.startswith(CUSTOM)
            keys[k] = v
        s = s[m.end():]
    return keys, s, again


def links(doc, t):
    urls = {}  # position -> [URL or None]
    for pos, a in t.by_pos.items():
        if t.read and t.width is not None and pos < t.width and "link" in a:
            urls[pos] = []
    for a in t.columns.values():
        if "link" not in a:
            continue
        tpl, me = a["link"], next((p for p, b in t.by_pos.items() if b is a), None)
        if not fits_ext("links", "url-template", tpl):
            doc.report("link-invalid", a.line, tpl)
            urls.pop(me, None)
            continue
        if not t.read:
            continue
        try:
            at = {n: me if n == "$" else position(t, n) for n in PLACE.findall(tpl) if n}
        except KeyError:
            if t.width is not None:
                doc.report("link-invalid", a.line, tpl)
            urls.pop(me, None)
            continue
        if me not in urls:
            continue
        only = (m := PLACE.fullmatch(tpl)) and m[1]
        for r in t.records:
            v = {n: None if p is None else r[p] for n, p in at.items()}
            urls[me].append(None if not all(v.values()) else v[only] if only else
                            PLACE.sub(lambda m: quote(v[m[1]], safe="") if m[1] else "{", tpl))
        bad = next((u for u in urls[me] if u and not re.fullmatch(LINK_URL, u)), None)
        if bad is not None:
            doc.report("link-unsafe", a.line, bad)
    cells = {}
    for kw, payload, line in t.ext_lines:
        if kw != "link":
            continue
        keys, url, again = link_line(payload)
        for _ in range(again):
            doc.report("key-duplicate", line, payload)
        if "col" not in keys or ("row" in keys) == ("key" in keys) or not url or " " in url:
            doc.report("link-invalid", line, payload)
            continue
        if not re.fullmatch(LINK_URL, url):
            doc.report("link-unsafe", line, payload)
        if not t.read:
            continue
        try:
            pos, row = position(t, keys["col"]), None
        except KeyError:
            doc.report("link-unresolved", line, payload)
            continue
        if "row" in keys:
            row = int(keys["row"]) if re.fullmatch("[0-9]+", keys["row"]) and int(keys["row"]) < len(t.records) else None
        else:
            pk = [t.bindings.get(c) for c in t.primary_key or []]
            if pk and None not in pk:
                row = next((i for i, r in enumerate(t.records) if [r[p] for p in pk] == keys["key"]), None)
        if row is None or pos is None:
            doc.report("link-unresolved", line, payload)
            continue
        if (pos, row) in cells:
            doc.report("link-duplicate", line, payload)
        cells[pos, row] = url
    for (pos, row), url in cells.items():
        urls.setdefault(pos, [None] * len(t.records))[row] = url
    shown = lambda u: u if u and re.fullmatch(LINK_URL, u) else None
    for pos, us in urls.items():
        name = t.by_pos[pos].get("name") if pos in t.by_pos else t.header_cells[pos] if t.header else None
        t.links[name if name is not None else str(pos)] = [shown(u) for u in us]


def sizes(doc, t, cols):
    for k in EXT["sizes"]["table"]:
        if k in t.keys and not fits_ext("sizes", "uint", t.keys[k]):
            doc.report("size-invalid", t.line, k)
        elif k == "columns" and k in t.keys and t.width is not None and int(t.keys[k]) != t.width:
            doc.report("columns-mismatch", t.line, f"columns={t.keys[k]}, found {t.width}")
    for pos, a, typ, vals, split, read1 in cols:
        n = a.get("max-value-length")
        if n is None:
            continue
        if not fits_ext("sizes", "uint", n):
            doc.report("size-invalid", a.line, name_of(a))
        elif vals is not None and int(n) != max((len(v or "") for v in vals), default=0):
            doc.report("max-value-length-mismatch", a.line, name_of(a))


def constraints(doc, c):
    pos, a, typ, vals, split, read1 = c
    ok = {}
    for k, d in EXT["constraints"]["column"].items():
        if k not in a:
            continue
        v, good = a[k], True
        if not fits_ext("constraints", d["kind"], v) or ("types" in d and plain(typ) not in d["types"]):
            good = False
        elif d["kind"] == "bound":
            v = value_of(typ, v)
            good = v is not None and not nan(v)
        elif d["kind"] == "uint":
            v = int(v)
        elif d["kind"] == "regex":
            try:
                v = re.compile(v)
            except re.error:
                good = False
        low = ok.get(d.get("not_less_than"))
        if good and low is not None and v < low:
            good = False
        if good:
            ok[k] = v
        else:
            doc.report(d["invalid"], a.line, f"{k}, {name_of(a)}")
    if vals is None:
        return ok
    some = [v for v in vals if v is not None]
    parts = [x for v in some for x in split(v)]

    def outside(bound, below):
        for x in parts:
            v = read1(x)
            if v is None or nan(v) or (v < bound if below else v > bound):
                return True
        return False
    broken = {
        "min": lambda v: outside(v, True),
        "max": lambda v: outside(v, False),
        "len-min": lambda v: any(len(x) < v for x in parts),
        "len-max": lambda v: any(len(x) > v for x in parts),
        "pattern": lambda v: any(not v.fullmatch(x) for x in parts),
    }
    for k, v in ok.items():
        if broken[k](v):
            doc.report("constraint-violation", a.line, f"{k}, {name_of(a)}")
    return ok


def analytics(doc, t, cols):
    for pos, a, typ, vals, split, read1 in cols:
        for k, d in EXT["analytics"]["column"].items():
            if k in a and not fits_ext("analytics", d["kind"], a[k]):
                doc.report(d["invalid"], a.line, f"{k}={a[k]}")
            elif k == "order" and k in a and vals is not None:
                seq = [read1(v) if plain(typ) in NUM | TIMES else v for v in vals if v is not None]
                seq = [v for v in seq if not nan(v)]
                if a[k] == "desc":
                    seq.reverse()
                if None in seq or any(y < x for x, y in zip(seq, seq[1:])):
                    doc.report("order-mismatch", a.line, name_of(a))
    names, lines = EXT["analytics"]["lines"]["agg-*"]["known"], {}
    for kw, payload, line in t.ext_lines:
        if not kw.startswith("agg-"):
            continue
        n = kw[4:]
        if n not in names:
            doc.report("agg-unknown", line, kw)
            continue
        if n in lines:
            doc.report("agg-duplicate", line, kw)
        lines[n] = (payload, line)
    at = {c[0]: c for c in cols if c[0] is not None}
    for n, (payload, line) in lines.items():
        d = names[n]
        try:
            cells = split_line(payload, t.d, t.q, 0)
        except Fail:
            doc.report("analytics-invalid", line, f"agg-{n}")
            continue
        if t.width is None:
            continue
        want = {}
        for p, s in enumerate(cells):
            if s == "" and p < t.width:
                continue
            typ = at[p][2] if p in at else None
            v = value_of({"uint": "long", "number": "double", "same type": typ}[d["result"]], s) if p < t.width and ("types" not in d or plain(typ) in d["types"]) else None
            if v is None or (d["result"] == "uint" and v < 0):
                want = None
                break
            want[p] = v
        if want is None:
            doc.report("analytics-invalid", line, f"agg-{n}")
            continue
        t.aggregates[n] = cells
        for p, v in want.items():
            vals = [r[p] for r in t.records]
            some = [x for x in vals if x is not None]
            if n == "avg" or (n == "sum" and at[p][2] in ("float", "double")):
                continue
            if n.startswith("count"):
                got = {"count-nonnull": len(some), "count-null": len(vals) - len(some), "count-distinct": len(set(some))}[n]
            else:
                got = [at[p][5](x) for x in some]
                bad = None in got
                got = [x for x in got if not nan(x)]
                if bad or not got:
                    got = None
                else:
                    got = {"sum": sum, "min": min, "max": max}[n](got)
            if got != v:
                doc.report("agg-mismatch", line, f"agg-{n}: {v}, found {got}")
                break
