"""Runs txtab against the shared corpus (texttables/fixtures/fixtures.yaml, see fixtures/README.md).

    python tests/fixtures_runner.py [filter]        # or: pytest

The corpus is found at $TXTAB_FIXTURES, else ../texttables/fixtures next to this repository.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

import yaml  # noqa: E402

from txtab import CODES, DirectorySource, apply_sql, open_table, parse, parse_archive, verify_ok  # noqa: E402

ROOT = os.environ.get("TXTAB_FIXTURES") or os.path.normpath(os.path.join(HERE, "..", "..", "texttables", "fixtures"))


def load_manifest() -> tuple[list[str], list[dict]]:
    with open(os.path.join(ROOT, "fixtures.yaml"), encoding="utf-8") as f:
        head, entries = list(yaml.safe_load_all(f))
    return head["error_kinds"], entries


def J(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, sort_keys=False)


def check(entry: dict) -> tuple[str, list[str]]:
    """Returns ("pass" | "fail" | "gap", messages)."""
    x = entry.get("expect") or {}
    errs: list[str] = []

    def eq(what: str, got: Any, want: Any) -> None:
        if J(got) != J(want):
            errs.append(f"{what}: got {J(got)}, want {J(want)}")

    path = os.path.join(ROOT, entry["id"])
    with open(path, "rb") as f:
        data = f.read()
    directory = os.path.dirname(path)
    comment = None
    opened: dict[int, Any] = {}
    if entry["id"].startswith("archive/"):
        r = parse_archive(data, os.path.basename(path), DirectorySource(directory))
        doc, source, comment = r.doc, r.source, r.comment
        if r.gap:
            return "gap", [r.gap]
        opened.update(r.opened)
    else:
        doc, source = parse(data), DirectorySource(directory)

    if x.get("recognized") is False:
        eq("recognized", doc.recognized, False)
        return ("fail" if errs else "pass"), errs
    eq("recognized", doc.recognized, True)
    if "parse" in x:
        eq("parse", "ok" if doc.ok else "fail", x["parse"])
    if "error_kind" in x:
        eq("error_kind", doc.error.code if doc.error else None, x["error_kind"])
    if "warnings" in x:
        eq("warnings", sorted(d.code for d in doc.warnings), sorted(x["warnings"]))
    if "verify" in x:
        eq("verify", "ok" if verify_ok(doc) else "fail", x["verify"])
    if "tables_read" in x:
        eq("tables_read", len(doc.tables), x["tables_read"])
    for key, attr in (("prefix", "prefix"), ("version", "version"), ("encoding", "encoding")):
        if key in x:
            eq(key, getattr(doc, attr), x[key])
    for k, v in (x.get("first_line") or {}).items():
        eq(f"first_line.{k}", doc.first_line.get(k), v)
    if "meta" in x:
        eq("meta", doc.meta, x["meta"])
    if "notes" in x:
        eq("notes", [{"target": n.target} for n in doc.notes], x["notes"])

    if doc.ok and source is not None:
        for t in doc.tables:
            if t.reference is not None and t.index not in opened:
                opened[t.index] = open_table(t, source)
        gap = next((r.gap for r in opened.values() if r.gap), None)
        if gap:
            return "gap", [gap]

    for k, want in enumerate(x.get("tables") or []):
        if k >= len(doc.tables):
            errs.append(f"tables[{k}] missing")
            continue
        t = doc.tables[k]
        p = f"tables[{k}]"
        simple = {
            "name": t.name, "rows": t.rows, "rows_read": t.rows_read, "storage": t.storage, "reference": t.reference,
            "columns": sum(1 for c in t.columns if c.physical), "delim": t.delim, "encoding": t.encoding,
            "header": str(t.header), "data_size": t.data_size,
        }
        for key, v in want.items():
            if key in simple:
                eq(f"{p}.{key}", simple[key], v)
            elif key == "meta":
                if not v:
                    eq(f"{p}.meta", t.meta, {})
                for mk, mv in v.items():
                    eq(f"{p}.meta.{mk}", t.meta.get(mk), mv)
            elif key == "aggregates":
                for a, vals in v.items():
                    eq(f"{p}.aggregates.{a}", t.aggregates.get(a), vals)
            elif key == "computed":
                if "virtual" in v:
                    eq(f"{p}.computed.virtual", [c.name for c in t.columns if c.computed and not c.materialized],
                       v["virtual"])
                if "materialized" in v:
                    eq(f"{p}.computed.materialized", [c.name for c in t.columns if c.computed and c.materialized],
                       v["materialized"])
            elif key == "charts":
                if "count" in v:
                    eq(f"{p}.charts.count", len(t.charts), v["count"])
                if "types" in v:
                    eq(f"{p}.charts.types", [c.type for c in t.charts if c.engine is None], v["types"])
                if "engines" in v:
                    eq(f"{p}.charts.engines", [c.engine for c in t.charts if c.engine is not None], v["engines"])
            elif key == "notes":
                if "count" in v:
                    eq(f"{p}.notes.count", len(t.notes), v["count"])
                if "targets" in v:
                    eq(f"{p}.notes.targets", [n.target for n in t.notes], v["targets"])
                if "resolved_rows" in v:
                    eq(f"{p}.notes.resolved_rows", [n.resolved_row for n in t.notes], v["resolved_rows"])
                if "texts" in v:
                    eq(f"{p}.notes.texts", [n.text for n in t.notes], v["texts"])
            elif key == "links":
                if "count" in v:
                    eq(f"{p}.links.count", len(t.links), v["count"])
            else:
                errs.append(f"{p}.{key}: the runner does not check this field")

    for sec, n in (x.get("sql") or {}).items():
        eq(f"sql.{sec}", sum(1 for line in doc.sql if line.section == sec.replace("_", "-")), n)
    if "apply" in x:
        applied = apply_sql(doc, x["apply"]["target"], source=source)
        if "order" in x["apply"]:
            eq("apply.order", [line.line for line in applied.lines], x["apply"]["order"])
        if "warnings" in x["apply"]:
            eq("apply.warnings", sorted(w.code for w in applied.warnings), sorted(x["apply"]["warnings"]))
        if "references" in x["apply"]:
            eq("apply.references", applied.references, x["apply"]["references"])
    for key, want in (x.get("open") or {}).items():
        t = doc.table(key) or (doc.table(int(key)) if str(key).isdigit() else None)
        if t is None:
            errs.append(f"open.{key}: no such table")
            continue
        r = opened.get(t.index)
        if r is None:
            errs.append(f"open.{key}: not opened")
            continue
        if "rows_read" in want:
            eq(f"open.{key}.rows_read", t.rows_read, want["rows_read"])
        if "warnings" in want:
            eq(f"open.{key}.warnings", sorted(d.code for d in r.diagnostics if d.severity == "WARN"),
               sorted(want["warnings"]))
        if r.error:
            errs.append(f"open.{key}: {r.error}")
    if "comment" in x:
        c = x["comment"]
        if comment is None:
            errs.append("comment: not an archive")
        else:
            for key, attr in (("truncated", "truncated"), ("flag_line", "flag_line"), ("kept_tables", "kept_tables"),
                              ("contains_comments", "contains_comments"),
                              ("equals_main_without_data", "equals_main_without_data")):
                if key in c:
                    eq(f"comment.{key}", getattr(comment, attr), c[key])
            if "max_bytes" in c and comment.bytes > c["max_bytes"]:
                errs.append(f"comment: {comment.bytes} bytes > {c['max_bytes']}")
            for k in c.get("includes", []):
                if k not in comment.keywords:
                    errs.append(f"comment: missing {k}")
            for k in c.get("excludes", []):
                if k in comment.keywords:
                    errs.append(f"comment: has {k}")
    if errs and doc.error:
        errs.append(f"(parser: {doc.error})")
    return ("fail" if errs else "pass"), errs


def main(argv: Optional[list[str]] = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    flt = argv[0] if argv else ""
    kinds, entries = load_manifest()
    counts = {"pass": 0, "fail": 0, "gap": 0}
    if sorted(kinds) != sorted(CODES):
        print(f"error_kinds differ from the registry: {sorted(set(CODES) ^ set(kinds))}")
        counts["fail"] += 1
    for e in entries:
        if e.get("superseded_by") or flt not in e["id"]:
            continue
        status, msgs = check(e)
        counts[status] += 1
        if status != "pass":
            print(f"{status.upper():4} {e['id']}")
            for m in msgs:
                print(f"     {m}")
    print(f"\n{counts['pass']} passed, {counts['fail']} failed, {counts['gap']} not implemented here "
          f"(of {len(entries)} fixtures)")
    return 1 if counts["fail"] else 0


if __name__ == "__main__":
    sys.exit(main())
