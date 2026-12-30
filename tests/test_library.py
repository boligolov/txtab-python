"""What the fixtures of the specification do not cover: peek, describe, markdown, and files on a disk."""

import subprocess
import sys

import pytest

import txtab
from txtab import NewTable, WriteError, write_file

MAIN = """# texttables=1
# table name=orders reference=orders.csv delim=comma encoding=windows-1251 rows=1
# column name=id type=long
# column name=client type=string
"""


def test_public_names():
    assert all(callable(getattr(txtab, n)) or n == "CODES" for n in txtab.__all__)


def test_no_database_drivers():
    """The library writes SQL and never runs it; programs do, with their own drivers."""
    code = "import sys, txtab; print([m for m in ('sqlite3', 'psycopg', 'pymysql', 'duckdb') if m in sys.modules])"
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env={**__import__("os").environ, "PYTHONPATH": "src"}).stdout.strip() == "[]"


def test_peek(tmp_path):
    assert txtab.peek(MAIN.encode() + b"\n") == MAIN
    assert txtab.peek(b"\xef\xbb\xbf# texttables=1\n# column name=a\na\n1\n") == "# texttables=1\n# column name=a\n"
    assert txtab.peek(b"id,client\n") is None and txtab.peek(b"") is None
    f = tmp_path / "t.txtab.zip"
    write_file(f, [NewTable("t", [{"name": "a", "type": "int"}], [["1"]])])
    assert txtab.peek(f.read_bytes()) == "# texttables=1\n# table name=t rows=1\n# column name=a type=int\n"
    for bad in (b"PK\x03\x04", b"# texttables=1\n\xff\n"):
        with pytest.raises(ValueError):
            txtab.peek(bad)


def test_markdown():
    out = txtab.markdown(txtab.parse("""# texttables=1
# meta-as-of 2026-11-01
# table name=orders primary-key=id description="A <b>bold</b> | text"
# column name=id type=long
# column name=status type=byte unit=@id enum=1|2
# value col=status 1 New
# note key=5 col=status author=ann Ask *her*
id;status;`x|y`
5;1;
""".encode()), "shop")
    assert out.startswith("# shop\n\n- As of: 2026-11-01\n")
    assert r"A \<b\>bold\</b\> \| text" in out
    assert "| `status` | `byte` | see `id` | one of `1`, `2` |" in out and "| `1` | New |" in out
    assert r"| `` `x\|y` `` |" in out
    assert r"- `id` = `5`, `status`: Ask \*her\* (ann)" in out

    out = txtab.markdown(txtab.parse(b"# texttables=1\n# column name=a type=int\na;\n1;2\n"), "t")
    assert "| `a` | `int` |\n| `column 1` |  |\n" in out


def test_describe(tmp_path):
    data = 'Order ID;Сумма;zip;when;ok;note\n1;1.50;00123;2026-01-02;true;"a;\nb"\n2;NA;12345;;false;\n'.encode("cp1251")
    with pytest.raises(ValueError, match="encoding"):
        txtab.describe(data, "Orders 2026.csv")
    text = txtab.describe(data, "Orders 2026.csv", "windows-1251")
    assert text == """# texttables=1
# table name=Orders_2026 reference="Orders 2026.csv" delim=semicolon encoding=windows-1251 rows=2
# column name=Order_ID title="Order ID" type=int
# column name=column_1 title=Сумма type=decimal null=NA
# column name=zip type=string
# column name=when type=date
# column name=ok type=boolean
# column name=note type=string
"""
    (tmp_path / "Orders 2026.csv").write_bytes(data)
    (tmp_path / "a.txtab").write_text(text, encoding="utf-8", newline="\n")
    assert txtab.load(tmp_path / "a.txtab").verified


@pytest.mark.parametrize("data, delim", [(b"", None), (b"a,b\n1\n", "comma"), (b"a,a\n", None), (b'a,b\n"1,2\n', "comma"), (b"a,b\n", "ab"), (b"a\nx\0y\n", None)])
def test_describe_refuses(data, delim):
    with pytest.raises(ValueError):
        txtab.describe(data, "a.csv", delim=delim)


def test_identifier():
    used = set()
    names = ["id", "Order №", "order", "id", "2nd", "Сумма", "é--x_"]
    assert [txtab.identifier(n, used) for n in names] == ["id", "Order_No", "order", "id_2", "column_2nd", "column_5", "e_x"]


def test_write_file(tmp_path):
    f = tmp_path / "t.txtab"
    t = lambda *r, **c: NewTable("t", [{"name": "a", **c}], [[v] for v in r])
    hard = ["", None, "\\N", "#x", " ", '"', "a\r\nb", "\\n", "ж;"]
    write_file(f, [t(*hard, type="string", default="\\")])
    doc = txtab.load(f)
    assert doc.verified and not doc.warnings and [r[0] for r in doc.tables[0].records] == hard
    before = f.read_bytes()
    for bad in (t("x", type="int"), t("a\0", type="string")):
        with pytest.raises(WriteError):
            write_file(f, [bad])
    assert f.read_bytes() == before and [p.name for p in tmp_path.iterdir()] == ["t.txtab"]


def test_records_of_a_function(tmp_path):
    f = tmp_path / "t.txtab"
    assert write_file(f, [NewTable("t", [{"name": "a", "type": "int"}], lambda: ([str(i)] for i in range(3)))]) == {"t": 3}
    assert txtab.load(f).verified
    with pytest.raises(WriteError, match="changed"):   # it can be read only once
        write_file(f, [NewTable("t", [{"name": "a", "type": "int"}], ([str(i)] for i in range(3)))])
