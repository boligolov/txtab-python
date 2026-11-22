"""A few direct tests of the public API, beyond the corpus."""

import txtab
from txtab.cli import main

ORDERS = b"""# texttables=0.1 delim=comma
# meta-source shop_db.orders
# table name=orders rows=3
# column name=id type=long role=id
# column name=amount type=decimal unit=USD role=measure agg=sum
# agg-sum ,1050.50
# sql-pre-data postgres CREATE TABLE orders (id bigint, amount numeric)
# sql-pre-data mysql-8.4 CREATE TABLE orders (id bigint, amount decimal(12,2))
# note key=1003 col=amount text="Refund pending"
id,amount
1001,500.00
1002,300.50
1003,250.00
"""


def test_parse_orders():
    doc = txtab.parse(ORDERS)
    assert doc.ok and doc.warnings == []
    t = doc.tables[0]
    assert (t.name, t.rows, t.rows_read) == ("orders", 3, 3)
    assert t.data.header == ["id", "amount"]
    assert t.aggregates["sum"] == ["", "1050.50"]
    assert [c.cell for c in t.columns] == [0, 1]
    assert t.notes[0].resolved_row == 2 and t.notes[0].target == "cell"


def test_sql():
    doc = txtab.parse(ORDERS)
    applied = txtab.apply_sql(doc, "mysql")
    assert [x.token for x in applied.lines] == ["mysql-8.4"]
    assert [w.code for w in applied.warnings] == ["sql-dialect-family"]


def test_fail_stops():
    doc = txtab.parse(b"# texttables=0.1\n# table\nid\n1\n")
    assert not doc.ok and doc.error.code == "table-missing-rows" and doc.error.line == 2


def test_not_txtab():
    assert not txtab.parse(b"id,name\n1,Ann\n").recognized


def test_describe_round_trip():
    text = txtab.describe_csv("Order ID;Amount;Note\n1;10.50;\"a; b\"\n2;3;\n", "orders.csv")
    doc = txtab.parse(text.encode())
    assert doc.ok and doc.warnings == []
    t = doc.tables[0]
    assert [c.type for c in t.columns] == ["int", "decimal", "string"]
    assert t.aggregates["sum"][:2] == ["3", "13.50"]


def test_cli_verify(tmp_path, capsys):
    p = tmp_path / "orders.txtab"
    p.write_bytes(ORDERS)
    assert main(["verify", str(p)]) == 0
    assert "ok" in capsys.readouterr().out
    p.write_bytes(ORDERS.replace(b"rows=3", b"rows=4"))
    assert main(["verify", str(p)]) == 1
