import hashlib
import shutil
import subprocess

import pytest

from txtab.cli import main
from txtab.sums import ALGORITHMS

MAIN = """# texttables=1
# table name=orders reference=orders.csv delim=comma encoding=windows-1251 rows=1
# column name=id type=long
# column name=client type=string
"""


@pytest.fixture
def shop(tmp_path):
    (tmp_path / "shop.txtab").write_text(MAIN, encoding="utf-8")
    (tmp_path / "orders.csv").write_bytes("id,client\n1,Анна\n".encode("cp1251"))
    return tmp_path


def test_verify(shop, capsys):
    f = shop / "shop.txtab"
    assert main(["verify", str(f)]) == 0
    assert "ok: orders (1 records)" in capsys.readouterr().out
    f.write_text(MAIN.replace("rows=1", "rows=2"), encoding="utf-8")
    assert main(["verify", str(f)]) == 1
    assert ":2: FAIL rows-mismatch: rows= is not the number of records: rows=2, records 1" in capsys.readouterr().out
    assert main(["verify", str(shop / "orders.csv")]) == 2
    assert main(["verify", str(shop / "absent.txtab")]) == 2


@pytest.mark.parametrize("algorithm", ALGORITHMS)
def test_sum(shop, capsys, algorithm):
    f, s = shop / "shop.txtab", shop / f"shop.txtab.{algorithm}"
    assert main(["sum", str(f), "-a", algorithm]) == 0
    assert s.read_bytes().split()[0].decode() == hashlib.new(algorithm, f.read_bytes()).hexdigest()
    assert main(["verify", str(f)]) == 0
    assert f"shop.txtab.{algorithm} matches" in capsys.readouterr().out
    if tool := shutil.which(f"{algorithm}sum"):   # the usual program reads it too
        assert subprocess.run([tool, "-c", s.name], cwd=shop, capture_output=True).returncode == 0
    (shop / "orders.csv").write_bytes("id,client\n1,Инна\n".encode("cp1251"))
    assert main(["verify", str(f)]) == 1
    assert "FAIL orders.csv: the checksum differs" in capsys.readouterr().out


def test_sum_default_and_several(shop):
    f = str(shop / "shop.txtab")
    assert main(["sum", f]) == 0
    assert [p.suffix for p in shop.glob("shop.txtab.*")] == [".sha256"]
    assert main(["sum", f, "-a", "md5", "-a", "sha1"]) == 0
    assert sorted(p.suffix for p in shop.glob("shop.txtab.*")) == [".md5", ".sha1", ".sha256"]


def test_sum_file_of_other_programs(shop, capsys):
    f = shop / "shop.txtab"
    h = lambda n: hashlib.sha256((shop / n).read_bytes()).hexdigest().upper()
    sums = shop / "shop.txtab.sha256"
    sums.write_bytes(f"{h('shop.txtab')} *shop.txtab\r\n{h('orders.csv')} *orders.csv\r\n".encode())
    assert main(["verify", str(f)]) == 0
    sums.write_text(f"{h('shop.txtab')}  shop.txtab\n{'0' * 64}  ../secret\nhello\n", encoding="utf-8")
    capsys.readouterr()
    assert main(["verify", str(f)]) == 1
    out = capsys.readouterr().out
    assert "../secret: outside the directory" in out and "line 3: not a sha256 hash" in out and "orders.csv: has no checksum" in out


def test_sum_without_a_file_it_needs(shop, capsys):
    (shop / "orders.csv").unlink()
    assert main(["sum", str(shop / "shop.txtab")]) == 1
    assert not (shop / "shop.txtab.sha256").exists()


def test_doc(tmp_path, capsys):
    f = tmp_path / "shop.txtab"
    f.write_text("""# texttables=1
# meta-as-of 2026-11-01
# table name=orders primary-key=id description="A <b>bold</b> | text"
# column name=id type=long
# column name=status type=byte unit=@id enum=1|2
# value col=status 1 New
# note key=5 col=status author=ann Ask *her*
id;status;`x|y`
5;1;
""", encoding="utf-8")
    assert main(["doc", str(f)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("# shop\n\n- As of: 2026-11-01\n")
    assert r"A \<b\>bold\</b\> \| text" in out
    assert "| `status` | `byte` | see `id` | one of `1`, `2` |" in out and "| `1` | New |" in out
    assert r"| `` `x\|y` `` |" in out
    assert r"- `id` = `5`, `status`: Ask \*her\* (ann)" in out


def test_ddl_and_peek(shop, capsys):
    f = str(shop / "shop.txtab")
    assert main(["ddl", "postgres", f]) == 0
    assert capsys.readouterr().out == 'create table "orders" (\n  "id" bigint,\n  "client" text\n);\n'
    assert main(["ddl", "nothing", f]) == 1
    assert main(["peek", f]) == 0
    assert capsys.readouterr().out == MAIN
