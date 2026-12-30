import sqlite3

import pytest

import txtab
from txtab.cli import main
from txtab.write import NewTable, WriteError, write_file

SHOP = """
create table clients (id integer primary key, "First name" varchar(20) not null, vip boolean default 0, note text default 'it''s; #1');
create table orders (id integer primary key autoincrement, client integer references clients on delete cascade, amount decimal(10,2), placed datetime default current_timestamp,
  file blob, rate real, line text, odd date, unique (client, amount), check (amount > 0));
create index by_client on orders (client);
create index part on orders (client) where amount > 5;
create view v as select 1;
insert into clients values (1, 'Анна', 1, null), (2, '', 0, ''), (3, '\\N', null, 'a' || char(10) || 'b\\n;"q"');
insert into orders values (1, 1, 5.5, '2026-01-02 03:04:05', x'00ff', 0.1, null, '2026-01-01'), (2, 2, 7, null, null, 1e300, '', 'yesterday'), (9, null, null, null, x'', null, '# x', null);
"""


@pytest.fixture
def shop(tmp_path):
    db = sqlite3.connect(tmp_path / "shop.db")
    db.executescript(SHOP)
    db.close()
    return tmp_path


def rows(path, table):
    db = sqlite3.connect(path)
    try:
        return db.execute(f'select * from "{table}" order by 1').fetchall()
    finally:
        db.close()


@pytest.mark.parametrize("suffix", [".txtab", ".txtab.zip"])
def test_there_and_back(shop, capsys, suffix):
    f = shop / f"shop{suffix}"
    assert main(["dump", f"sqlite:{shop / 'shop.db'}", "-o", str(f)]) == 0
    said = capsys.readouterr()
    assert "2 tables, 6 records" in said.out
    for x in ("CHECK", "view", "index of another kind", "name of a column", "orders.odd: a value is no date ('yesterday')"):
        assert x in said.err
    assert main(["verify", str(f)]) == 0
    assert "sha256 matches" in capsys.readouterr().out
    doc = txtab.load(f)
    assert not doc.warnings
    t = doc.table("orders")
    assert t.unique == [["client", "amount"]] and t.index == [["client"]]
    assert t.foreign_keys == [{"columns": ["client"], "table": "clients", "target": ["id"], "on_delete": "cascade"}]
    assert t.records[0] == ["1", "1", "5.5", "2026-01-02T03:04:05", "AP8=", "0.1", None, "2026-01-01"]
    assert [r[-1] for r in doc.table("clients").records] == [None, "", 'a\nb\\n;"q"']
    new = shop / "new.db"
    assert main(["restore", str(f), f"sqlite:{new}"]) == 0, capsys.readouterr().err
    for name in ("clients", "orders"):
        assert rows(new, name) == rows(shop / "shop.db", name)
    capsys.readouterr()
    assert main(["restore", str(f), f"sqlite:{new}"]) == 1   # never on top of tables that are there
    assert "already exists" in capsys.readouterr().err and len(rows(new, "orders")) == 3


def test_dump_again_is_the_same(shop):
    a, b, new = shop / "a.txtab", shop / "b.txtab", shop / "new.db"
    assert main(["dump", f"sqlite:{shop / 'shop.db'}", "-o", str(a)]) == 0
    assert main(["restore", str(a), f"sqlite:{new}"]) == 0
    assert main(["dump", f"sqlite:{new}", "-o", str(b)]) == 0
    text = lambda f: [s for s in f.read_text(encoding="utf-8").splitlines() if not s.startswith("# meta-")]
    assert [s.replace(' title="First name"', "").replace("id;First name", "id;First_name") for s in text(a)] == text(b)


def test_choices(shop, capsys):
    db, f = f"sqlite:{shop / 'shop.db'}", shop / "x.txtab"
    assert main(["dump", db, "-o", str(f), "-t", "orders", "--no-data", "-a", "md5"]) == 0
    doc = txtab.load(f)
    assert [t.name for t in doc.tables] == ["orders"] and not doc.tables[0].records and not doc.tables[0].foreign_keys
    assert (shop / "x.txtab.md5").exists() and not (shop / "x.txtab.sha256").exists()
    assert main(["dump", db, "-o", str(f)]) == 1 and "--force" in capsys.readouterr().err
    assert main(["dump", db, "-o", str(shop / "y.txtab"), "-t", "nothing"]) == 1
    assert main(["dump", f"sqlite:{shop / 'absent.db'}", "-o", str(shop / "y.txtab")]) == 1
    assert not (shop / "absent.db").exists() and not (shop / "y.txtab").exists()
    assert main(["dump", "oracle:x", "-o", str(shop / "y.txtab")]) == 1


def test_restore_checks_first(shop, capsys):
    f, new = shop / "shop.txtab", shop / "new.db"
    assert main(["dump", f"sqlite:{shop / 'shop.db'}", "-o", str(f)]) == 0
    f.write_text(f.read_text(encoding="utf-8").replace("Анна", "Инна"), encoding="utf-8", newline="\n")
    assert main(["restore", str(f), f"sqlite:{new}"]) == 1
    assert "the checksum differs" in capsys.readouterr().err and not new.exists()
    assert main(["restore", str(f), f"sqlite:{new}", "--force"]) == 0
    assert rows(new, "clients")[0][1] == "Инна"


def test_sql_of_the_file_needs_a_word(tmp_path, capsys):
    f, new = tmp_path / "a.txtab", tmp_path / "new.db"
    f.write_text("# texttables=1\n# sql-post-data sqlite create view v as select 'a;b' as x, a from t\n# table name=t\n# column name=a type=int\na\n1\n", encoding="utf-8")
    assert main(["restore", str(f), f"sqlite:{new}"]) == 1
    assert "create view v" in capsys.readouterr().err and not new.exists()
    assert main(["restore", str(f), f"sqlite:{new}", "--run-sql"]) == 0
    assert rows(new, "v") == [("a;b", 1)]


def test_failure_leaves_nothing(tmp_path, capsys):
    f, new = tmp_path / "a.txtab", tmp_path / "new.db"
    f.write_text("# texttables=1\n# table name=a primary-key=id\n# column name=id type=int\nid\n1\n# table name=b\n# column name=a type=int references=a\na\n5\n", encoding="utf-8")
    assert main(["restore", str(f), f"sqlite:{new}"]) == 1
    assert "refer to nothing" in capsys.readouterr().err
    db = sqlite3.connect(new)
    assert db.execute("select count(*) from sqlite_master").fetchone() == (0,)
    db.close()


def test_ddl_with_data(tmp_path, capsys):
    f = tmp_path / "a.txtab"
    f.write_text("# texttables=1\n# table name=t\n# column name=a type=boolean true=Y false=N\n# column name=b type=string null=\"\"\na;b\nY;it's\nN;\n", encoding="utf-8")
    assert main(["ddl", "sqlite", str(f), "--data"]) == 0
    db = sqlite3.connect(":memory:")
    db.executescript(capsys.readouterr().out)
    assert db.execute("select * from t").fetchall() == [(1, "it's"), (0, None)]


def test_mixed_values_are_refused(tmp_path, capsys):
    db = sqlite3.connect(tmp_path / "a.db")
    db.executescript("create table t (a text, b blob); insert into t values (x'01', 'text'), (x'02', null);")
    db.close()
    f = tmp_path / "a.txtab"
    assert main(["dump", f"sqlite:{tmp_path / 'a.db'}", "-o", str(f)]) == 0
    assert txtab.load(f).tables[0].records == [["AQ==", "text"], ["Ag==", None]]
    db = sqlite3.connect(tmp_path / "a.db")
    db.executescript("insert into t values ('text', null)")
    db.close()
    f.unlink()
    assert main(["dump", f"sqlite:{tmp_path / 'a.db'}", "-o", str(f)]) == 1
    assert "t.a has both" in capsys.readouterr().err and not f.exists()


def test_write_file_by_hand(tmp_path):
    f = tmp_path / "t.txtab"
    t = lambda *r, **c: NewTable("t", [{"name": "a", **c}], lambda: [[v] for v in r])
    hard = ["", None, "\\N", "#x", " ", '"', "a\r\nb", "\\n", "ж;"]
    write_file(str(f), [t(*hard, type="string", default="\\")])
    doc = txtab.load(f)
    assert doc.verified and not doc.warnings and [r[0] for r in doc.tables[0].records] == hard
    before = f.read_bytes()
    for bad in (t("x", type="int"), t("a\0", type="string")):
        with pytest.raises(WriteError):
            write_file(str(f), [bad])
    assert f.read_bytes() == before and [p.name for p in tmp_path.iterdir()] == ["t.txtab"]


def test_describe(tmp_path, capsys):
    f = tmp_path / "Orders 2026.csv"
    f.write_bytes('Order ID;Сумма;zip;when;ok;note\n1;1.50;00123;2026-01-02;true;"a;\nb"\n2;NA;12345;;false;\n'.encode("cp1251"))
    assert main(["describe", str(f)]) == 1 and "encoding" in capsys.readouterr().err
    assert main(["describe", str(f), "--encoding", "windows-1251"]) == 0
    out = tmp_path / "Orders 2026.txtab"
    assert out.read_text(encoding="utf-8") == """# texttables=1
# table name=Orders_2026 reference="Orders 2026.csv" delim=semicolon encoding=windows-1251 rows=2
# column name=Order_ID title="Order ID" type=int
# column name=column_1 title=Сумма type=decimal null=NA
# column name=zip type=string
# column name=when type=date
# column name=ok type=boolean
# column name=note type=string
"""
    assert main(["verify", str(out)]) == 0
    assert main(["describe", str(f), "--encoding", "windows-1251"]) == 1   # it is there already
