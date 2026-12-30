import sqlite3

import pytest

import txtab
from txtab import ddl
from txtab.ddl import RULES, DdlError, script, statements

SHOP = """# texttables=1
# table name=orders primary-key=id description="Orders of the shop"
# column name=id type=long identity=1
# column name=client type=long references=clients
# column name=status type=string(20) required=1 enum=new|done default=new
# column name=amount type=decimal(12,2)
# unique columns=client,amount
# index columns=status
id;client;status;amount;extra
1;7;new;5.00;x
# table name=clients primary-key=id
# column name=id type=long
id
7
"""


def doc(text):
    d = txtab.parse(text.encode())
    assert d.ok, d.error
    return d


def test_sqlite_accepts_it():
    s = script(doc(SHOP), "sqlite")
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.execute("pragma foreign_keys=on")
    for q in s.before + s.after:
        db.execute(q)
    db.execute("insert into clients values (7)")
    db.execute("insert into orders (client, amount) values (7, 5)")
    assert db.execute("select id, client, status, amount, extra from orders").fetchall() == [(1, 7, "new", 5, None)]
    for bad in ("insert into orders (client) values (8)", "insert into orders (status) values ('other')", "insert into orders (client, amount) values (7, 5)"):
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(bad)
    assert "orders: extra: not described: taken for a text" in s.notes


@pytest.mark.parametrize("dialect", RULES)
def test_foreign_keys_come_last(dialect):
    s = script(doc(SHOP), dialect)
    foreign = [i for i, q in enumerate(s.after) if "foreign key" in q]
    assert foreign in ([], [len(s.after) - 1])


def test_target_first_in_duckdb():
    s = script(doc(SHOP), "duckdb")
    made = [q.split('"')[1] for q in s.before if q.startswith("create table")]
    assert made == ["clients", "orders"]


def test_sql_of_the_file_wins():
    text = SHOP.replace("# unique", "# sql-pre-data postgres-17 CREATE TABLE orders (mine int);\n# sql-post-data postgres ANALYZE\n# sql-pre-data mysql SELECT 1\n# unique")
    s = script(doc(text), "postgres")
    assert "CREATE TABLE orders (mine int)" in s.before and not any('"orders"' in q for q in s.before)
    assert s.after == ["ANALYZE"]
    assert any('"orders"' in q for q in script(doc(text), "postgres-18").before)
    assert script(doc(text), "mysql").before[0] == "SELECT 1"


def test_script_from_a_file(tmp_path):
    (tmp_path / "schema.sql").write_text("create type mood as enum ('ok');\n", encoding="utf-8")
    f = tmp_path / "a.txtab"
    f.write_text("# texttables=1\n# sql-pre-data postgres reference=schema.sql\n# table name=t\n# column name=a type=int\na\n1\n", encoding="utf-8")
    assert script(txtab.load(f), "postgres").before[0] == "create type mood as enum ('ok')"
    (tmp_path / "schema.sql").unlink()
    with pytest.raises(DdlError, match="schema.sql cannot be read"):
        script(txtab.load(f), "postgres")
    (tmp_path / "schema.sql").write_bytes(b"select '\xff'")
    with pytest.raises(DdlError, match="schema.sql is not UTF-8"):
        script(txtab.load(f), "postgres")


def test_refusals():
    with pytest.raises(DdlError, match="no rules for db2"):
        script(doc(SHOP), "db2")
    with pytest.raises(DdlError, match="name"):
        script(doc("# texttables=1\na\n1\n"), "postgres")
    with pytest.raises(DdlError, match="too long"):
        script(doc(f"# texttables=1\n# table name={'a' * 64}\n# column name=a type=int\n"), "postgres")


def test_quotes_in_names_and_texts():
    s = script(doc('# texttables=1\n# table name=t description="it\'s"\na"b;c\n1;2\n'), "postgres")
    assert '"a""b" text' in s.before[0] and s.after == ["""comment on table "t" is 'it''s'"""]


def test_arrays_keep_what_is_written():
    from txtab.ddl import value
    v = lambda x, t, db: value(x, {"name": "a", "type": t}, db)
    assert v("[1.50, null,12345678901234567890.123]", "decimal[]", "duckdb") == "[1.50,NULL,12345678901234567890.123]"
    assert v("[1.50, null]", "decimal[]", "postgres") == """'{"1.50",NULL}'"""
    assert v(r'["a\nb","q\"\\", ""]', "string[]", "postgres") == """'{"a\nb","q\\"\\\\",""}'"""
    assert v('[{"a": 1.50}, [1, 2]]', "json[]", "postgres") == """'{"{\\"a\\": 1.50}","[1, 2]"}'"""
    assert v('["AP8="]', "binary[]", "postgres") == r"""'{"\\x00ff"}'"""
    assert v("[ ]", "int[]", "postgres") == "'{}'" and v("[true]", "boolean[]", "duckdb") == "[true]"


def test_mysql_reads_moments_in_utc():
    d = doc("# texttables=1\n# table name=t\n# column name=a type=datetimetz\na\n2026-01-01T03:00:00+03:00\n")
    out = list(statements(d, script(d, "mysql")))
    assert out[0] == "set time_zone = '+00:00'" and "'2026-01-01 00:00:00'" in out[-1]


def test_duckdb_gets_the_record_referred_to_first():
    d = doc("# texttables=1\n# table name=t primary-key=id\n# column name=id type=int\n# column name=boss type=int references=t\nid;boss\n1;3\n2;1\n3;\n4;3\n")
    out = [q.partition("values\n")[2] for q in statements(d, script(d, "duckdb")) if q.startswith("insert")]
    assert out == ["(3, NULL)", "(1, 3),\n(4, 3)", "(2, 1)"]
    assert len([q for q in statements(d, script(d, "sqlite")) if q.startswith("insert")]) == 1


def test_dialects_with_versions():
    assert ddl.matches("postgres-17", "postgres-17-1") and ddl.matches("postgres-17-1", "postgres-17") and ddl.matches("postgres-17", "postgres")
    assert not ddl.matches("postgres-1", "postgres-17") and not ddl.matches("postgres-17-2", "postgres-17-1") and not ddl.matches("mysql", "postgres")
    for dialect in ("mysql-8.4", "postgres-", "Postgres"):
        with pytest.raises(ddl.DdlError):
            script(doc(SHOP), dialect)
        with pytest.raises(ddl.DdlError):
            txtab.sql_for(doc(SHOP), dialect)


def test_sql_written_in_the_file():
    d = doc("# texttables=1\n# sql-dql postgres SELECT 1\n# sql-post-data postgres-17 ANALYZE\n# table name=t\n# sql-pre-data postgres CREATE TABLE t (a int)\n# sql-pre-data mysql SELECT 2\na\n1\n")
    assert txtab.sql_for(d, "postgres") == ["CREATE TABLE t (a int)", "ANALYZE", "SELECT 1"]
    assert txtab.sql_for(d, "postgres-18", "sql-post-data") == [] and txtab.sql_for(d, "postgres", "sql-dql") == ["SELECT 1"]
    assert txtab.sql_for(d, "sqlite") == []


def test_data_gets_into_a_database():
    d = doc("# texttables=1\n# table name=t primary-key=id\n# column name=id type=long identity=1\n# column name=ok type=boolean true=Y false=N\n# column name=b type=binary\n"
            "# column name=s type=string null=\\N escape=backslash\nid;ok;b;s\n" + "".join(f"{i};Y;AP8=;it's\\n\"{i}\"\n" for i in range(1, 1200)) + "2000;N;;\n2001;;;\\N\n")
    out = list(statements(d, script(d, "sqlite")))
    assert len([q for q in out if q.startswith("insert")]) == 3   # 500 records each
    db = sqlite3.connect(":memory:")
    db.executescript(";\n".join(out) + ";")
    got = db.execute("select * from t order by id").fetchall()
    assert len(got) == 1201 and got[0] == (1, 1, b"\x00\xff", 'it\'s\n"1"') and got[-2:] == [(2000, 0, b"", ""), (2001, None, b"", None)]


def test_data_that_is_not_there():
    d = doc("# texttables=1\n# table name=t reference=absent.csv\n# column name=a type=int\n")
    with pytest.raises(DdlError, match="absent.csv cannot be read"):
        list(statements(d, script(d, "sqlite")))


@pytest.mark.parametrize("column", ["type=datetimetz default=2026-01-2T03:04:05+03:00", "type=datetimetz default=2026-02-30T03:04:05Z", 'type=int[] default="[1,2]="', "type=binary default=AP8"])
def test_a_default_that_is_not_of_the_type(column):
    with pytest.raises(DdlError, match="c: .* is not a "):
        script(doc(f"# texttables=1\n# table name=t\n# column name=c {column}\nc\n"), "postgres")


def test_a_numbered_column_without_data():
    d = doc("# texttables=1\n# table name=t\n# column name=id type=long identity=1\n# column name=a type=int\na\n1\n")
    assert not [q for q in statements(d, script(d, "mssql")) if "identity_insert" in q]
    d = doc("# texttables=1\n# table name=t\n# column name=id type=long identity=1\nid\n1\n")
    assert [q for q in statements(d, script(d, "mssql")) if "identity_insert" in q] == ["set identity_insert [t] on", "set identity_insert [t] off"]


def test_data_of_a_table_without_a_name():
    d = doc("# texttables=1\n# table rows=1\n# sql-pre-data sqlite CREATE TABLE x (id int)\nid\n1\n")
    with pytest.raises(DdlError, match="has no name"):
        next(statements(d, script(d, "sqlite")))   # before anything is made
