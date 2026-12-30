"""The shared fixtures of Text Tables 1: fixtures/core and fixtures/extensions of the specification."""

import json

import pytest
from conftest import SPEC

from txtab import CODES, parse, parse_archive
from txtab.errors import CORE, MESSAGES

UNKNOWN = {"column-unknown-attribute", "key-unknown", "keyword-unknown", "reference-not-found"}


def manifest(suite):
    f = SPEC / "fixtures" / suite / "fixtures.json"
    if not f.exists():
        pytest.skip(f"no fixtures at {f}: set TXTAB_SPEC", allow_module_level=True)
    m = json.loads(f.read_text(encoding="utf-8"))
    return m["error_kinds"], [e for e in m["entries"] if not e.get("superseded_by")]


CORE_KINDS, CORE_ENTRIES = manifest("core")
EXT_KINDS, EXT_ENTRIES = manifest("extensions")


def read(suite, e, extensions):
    f = SPEC / "fixtures" / suite / e["id"]
    return (parse_archive if f.name.endswith(".zip") else parse)(f.read_bytes(), str(f.parent), extensions)


def check(e, doc):
    x = e["expect"]
    if x.get("recognized") is False:
        assert not doc.recognized
        return
    if x.get("parse") == "fail":
        assert not doc.ok and doc.error.code == x["error_kind"]
        return
    assert doc.ok, doc.error
    if "warnings" in x:
        assert sorted(d.code for d in doc.warnings) == sorted(x["warnings"])
    assert sorted(d.code for d in doc.diagnostics if d.validator_only) == sorted(x.get("verify_errors", []))
    assert ("ok" if doc.verified else "fail") == x.get("verify", "ok")
    if "version" in x:
        assert doc.version == x["version"]
    for k, v in x.get("first_line", {}).items():
        assert doc.first_line.get(k) == v
    if "meta" in x:
        assert (doc.meta if x["meta"] == {} else {k: doc.meta.get(k) for k in x["meta"]}) == x["meta"]
    if "notes" in x:
        assert len(doc.notes) == len(x["notes"])
        for got, want in zip(doc.notes, x["notes"]):
            assert {k: got.get(k) for k in want} == want
    if "sql" in x:
        assert [{k: v for k, v in s.items() if k != "line"} for s in doc.sql] == x["sql"]
    if "table_count" in x:
        assert len(doc.tables) == x["table_count"]
    assert len(doc.tables) >= len(x.get("tables", []))
    for t, want in zip(doc.tables, x.get("tables", [])):
        check_table(t, dict(want))


def check_table(t, want):
    for k in ("name", "rows", "header", "header_cells", "primary_key", "unique", "index", "labels", "links"):
        if k in want:
            assert getattr(t, k) == want.pop(k), k
    if "rows_read" in want:
        assert (len(t.records) if t.read else None) == want.pop("rows_read")
    for i, r in (want.pop("records", None) or {}).items():
        assert t.records[int(i)] == r
    for c, pos in (want.pop("bindings", None) or {}).items():
        assert t.bindings[c] == pos
    for c, attrs in (want.pop("attrs", None) or {}).items():
        a = next((a for a in t.columns.values() if a.get("name") == c), {})
        assert {k: a.get(k) for k in attrs} == attrs
    if "meta" in want:
        m = want.pop("meta")
        assert (t.meta if m == {} else {k: t.meta.get(k) for k in m}) == m
    if "foreign_keys" in want:
        key = lambda d: json.dumps(d, sort_keys=True)
        assert sorted(t.foreign_keys, key=key) == sorted(want.pop("foreign_keys"), key=key)
    for c, v in want.pop("parsed", {}).items():
        assert t.parsed[c] == v
    assert not want, "the runner does not check these"


@pytest.mark.parametrize("e", CORE_ENTRIES, ids=lambda e: e["id"])
def test_core(e):
    check(e, read("core", e, ()))


@pytest.mark.parametrize("e", CORE_ENTRIES, ids=lambda e: e["id"])
def test_core_with_all_extensions(e):
    check(e, read("core", e, ("constraints", "formats", "analytics", "sizes", "links", "archive")))


@pytest.mark.parametrize("e", EXT_ENTRIES, ids=lambda e: e["id"])
def test_extensions(e):
    doc = read("extensions", e, e["extensions"])
    check(e, doc)
    if e["id"].endswith(".zip"):
        return
    core = read("extensions", e, ())
    assert core.ok and {d.code for d in core.warnings} - {d.code for d in doc.warnings} <= UNKNOWN
    for a, b in zip(core.tables, doc.tables):
        assert b.by_name or a.records == b.records


def test_codes():
    assert sorted(CORE_KINDS + EXT_KINDS) == sorted(CODES) == sorted(MESSAGES)


@pytest.mark.parametrize("name", ["core", "extensions", "ddl"])
def test_vocabulary_is_that_of_the_specification(name):
    import txtab.errors
    assert txtab.errors._load(f"{name}.json") == json.loads((SPEC / "spec" / f"{name}.json").read_text(encoding="utf-8"))
    assert CORE["version"] == "1"
