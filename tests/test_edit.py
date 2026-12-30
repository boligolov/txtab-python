import pytest
from conftest import SPEC

import txtab
from txtab import Editor

ORDERS = """# texttables=1 tables=2
# -- about the file
# strange line of the file
# -- about orders
# table name=orders rows=3 primary-key=id x-mine="a b"
# column name=id type=long
# -- the money
# column name=amount type=decimal unit=USD
# column name=text type=string null="" null=\\N escape=backslash
# note key=2 col=amount about two
# -- why row 0
# note row=0 about the first
# agg-sum ;6.00;
# -- the header
id;amount;text
# -- below the header
1;1.00;"a;b"
# -- below one
# note paid
2;2.00;
# note key=3 about three, under two
3;3.00;a\\nb
# x-tail
# table name=clients
id
7
"""


def edit(text=ORDERS):
    return Editor(text.encode())


@pytest.mark.parametrize("suite", ["core", "extensions"])
def test_unchanged_is_the_same_bytes(suite):
    n = 0
    for f in sorted((SPEC / "fixtures" / suite).rglob("*.txtab")):
        data = f.read_bytes()
        if txtab.parse(data, str(f.parent)).ok:
            assert Editor(data, str(f.parent)).bytes() == data, f
            n += 1
    assert n > 50


@pytest.mark.parametrize("suite", ["core", "extensions"])
def test_reversed_and_back(suite):
    """Every line that is no claim about the order survives two reversals."""
    for f in sorted((SPEC / "fixtures" / suite).rglob("*.txtab")):
        data = f.read_bytes()
        doc = txtab.parse(data, str(f.parent))
        if not doc.verified or any(len(t.records) < 2 or t.reference for t in doc.tables) or b"# page" in data:
            continue
        e = Editor(data, str(f.parent))
        for t in e.tables:
            t.rows.reverse()
        e = Editor(e.bytes(), str(f.parent))
        assert e.doc.verified, (f, e.doc.diagnostics)
        for t in e.tables:
            t.rows.reverse()
        back = txtab.parse(e.bytes(), str(f.parent))
        assert [t.records for t in back.tables] == [t.records for t in doc.tables], f
        strip = lambda ns: [{k: v for k, v in n.items() if k != "line"} for n in ns]
        assert sorted(map(str, strip(back.notes))) == sorted(map(str, strip(doc.notes))), f


def test_sort_moves_what_belongs_to_a_record():
    e = edit()
    e.table("orders").rows.reverse()
    out = e.bytes().decode()
    data = out[out.index("id;amount;text"):out.index("# table name=clients")]
    assert data == """id;amount;text
# -- below the header
3;3.00;a\\nb
# x-tail
2;2.00;
# note key=3 about three, under two
1;1.00;"a;b"
# -- below one
# note paid
"""
    assert "# note row=2 about the first" in out and "# agg-sum ;6.00;" in out and "# strange line of the file" in out


def test_removing_a_record():
    e = edit()
    t = e.table("orders")
    del t.rows[1]
    out = e.bytes().decode()
    assert "rows=2" in out and 'x-mine="a b"' in out
    assert "agg-sum" not in out and "about two" not in out
    assert "3;3.00;a\\nb\n# x-tail\n# note key=3 about three, under two\n" in out
    del t.rows[0]
    out = e.bytes().decode()
    assert "below one" not in out and "about the first" not in out and "why row 0" not in out
    assert "# -- the money" in out and "# -- the header" in out
    assert txtab.parse(out.encode()).verified


def test_changing_and_adding():
    e = edit()
    t = e.table("orders")
    t.rows[0]["text"] = "#1\n\\N"
    t.rows[1]["text"] = "x"
    t.rows[1]["id"] = "20"
    t.add({"id": "4", "text": None}, at=0)
    doc = txtab.parse(e.bytes())
    assert doc.verified and not doc.warnings[1:]   # the strange line
    assert doc.table("orders").records == [["4", None, None], ["1", "1.00", "#1\n\\N"], ["20", "2.00", "x"], ["3", "3.00", "a\nb"]]
    assert b"# note key=20 col=amount about two" in e.bytes() and b"# note row=1 about the first" in e.bytes()


def test_values_that_cannot_be_written():
    e = edit("# texttables=1\n# column name=a type=string null=NA\na\n1\n")
    e.table().rows[0]["a"] = "NA"
    with pytest.raises(ValueError, match="null"):
        e.bytes()
    e = edit("# texttables=1\na;b\n1;2\n")
    e.table().rows[0]["b"] = "x\ny"
    with pytest.raises(ValueError, match="line break"):
        e.bytes()


def test_describing():
    e = edit()
    t = e.table("orders")
    t.set_column("amount", unit=None, description="With VAT", required=True)
    t.set_column("extra", type="int")
    t.set(description="Orders")
    out = e.bytes().decode()
    assert '# -- the money\n# column name=amount type=decimal description="With VAT" required=1\n' in out
    assert "escape=backslash\n# column name=extra type=int\n" in out
    assert 'x-mine="a b" description=Orders\n' in out
    with_none = edit("# texttables=1\nid\n1\n")
    with_none.table().set_column("id", type="int")
    assert with_none.bytes() == b"# texttables=1\n# column name=id type=int\nid\n1\n"


def test_claims_that_stay_true_stay():
    text = "# texttables=1\n# table name=t max-value-length=3\n# column name=a type=int order=asc max-value-length=1\na;b\n1;xyz\n2;c\n"
    e = edit(text)
    e.table().rows[0]["b"] = "zyx"
    assert e.bytes().decode() == text.replace("xyz", "zyx")
    e.table().rows.reverse()
    assert b"order=" not in e.bytes() and b"max-value-length=1" in e.bytes()


def test_line_ends_and_mark():
    data = b"\xef\xbb\xbf# texttables=1\r\n# table rows=2\r\na\r\n1\r\n2"
    e = Editor(data)
    assert e.bytes() == data
    del e.table().rows[0]
    assert e.bytes() == b"\xef\xbb\xbf# texttables=1\r\n# table rows=1\r\na\r\n2"
