"""fixtures/sql and fixtures/write of the specification: SQL from a description, new and changed files."""

import json

import pytest
import suites
from conftest import SPEC

import txtab
from txtab import ddl


def entries(suite):
    f = SPEC / "fixtures" / suite / "fixtures.json"
    if not f.exists():
        pytest.skip(f"no fixtures at {f}: set TXTAB_SPEC", allow_module_level=True)
    return json.loads(f.read_text(encoding="utf-8"))["entries"]


@pytest.mark.parametrize("dialect", ddl.RULES)
@pytest.mark.parametrize("e", entries("sql"), ids=lambda e: e["id"])
def test_sql(e, dialect):
    path = SPEC / "fixtures" / "sql" / e["id"]
    text, reported = suites.sql(path, dialect, e.get("schemas", False))
    assert (text is None) == (dialect in e.get("refused", []))
    if text is not None:
        assert text == path.with_suffix(f".{dialect}.sql").read_bytes()
        assert reported == (dialect in e.get("reported", []))


@pytest.mark.parametrize("e", [e for e in entries("sql") if "before" in e], ids=lambda e: e["id"])
def test_versions(e):
    doc = txtab.load(SPEC / "fixtures" / "sql" / e["id"])
    assert {d: ddl.script(doc, d).before for d in e["before"]} == e["before"]


@pytest.mark.parametrize("e", [e for e in entries("sql") if "extract" in e or "extract_error" in e], ids=lambda e: e["id"])
def test_extract(e):
    doc = txtab.load(SPEC / "fixtures" / "sql" / e["id"])
    for dialect, want in e.get("extract", {}).items():
        for k in ("sql-pre-data", "sql-post-data", "sql-dql"):
            assert txtab.sql_for(doc, dialect, k) == want.get(k, [])
    for dialect in e.get("extract_error", []):
        with pytest.raises(ddl.DdlError):
            txtab.sql_for(doc, dialect)


@pytest.mark.parametrize("e", entries("write"), ids=lambda e: e["id"])
def test_write(e):
    path = SPEC / "fixtures" / "write" / e["id"]
    got = suites.written(e, path)
    if e.get("error"):
        assert got is None
        return
    assert got == (path if e["id"].startswith("new/") else path.with_suffix(".expected.txtab")).read_bytes()
    again = txtab.parse(got, str(path.parent))
    assert again.ok
    if e["id"].startswith("new/"):   # and it reads back as it was given
        assert again.verified and not again.warnings
        assert [t.records for t in again.tables] == [t["rows"] for t in e["tables"]]
