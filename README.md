# Text Tables for Python

**[txtab.dev](https://txtab.dev)** · [Guide](https://txtab.dev/guide/) · [Playground](https://txtab.dev/playground/) · [Specification](https://txtab.dev/spec/)

A CSV tells you the rows. It doesn't tell you whether `amount` is in dollars, why one value is empty, or which query made the file.

[Text Tables](https://txtab.dev) (`.txtab`) is a CSV with a few `#` lines that do. This library reads, checks, writes and changes such files, and makes database tables from them. It needs Python 3.10 or later and nothing else.

Here is a whole file, `orders.txtab`. The examples below use it:

```
# texttables=1
# meta-source shop database
# table name=orders primary-key=id
# column name=id type=long
# column name=placed type=date
# column name=amount type=decimal(12,2) unit=USD
# column name=customer type=string
# note col=amount Empty until the invoice is issued
id;placed;amount;customer
1;2026-10-30;500.00;Smith, Ann
2;2026-10-31;550.50;Lee, Bo
# note Paid twice, refund pending
3;2026-11-01;;Doe, Jo
```

## Install

```sh
pip install --pre txtab
```

`--pre` is needed while the library is in beta.

## Read a file

```python
import txtab

doc = txtab.load("orders.txtab")           # .txtab.zip works too
orders = doc.table("orders")

print(orders.header_cells)                 # ['id', 'placed', 'amount', 'customer']
print(orders.records[0])                   # ['1', '2026-10-30', '500.00', 'Smith, Ann']
print(orders.records[2])                   # ['3', '2026-11-01', None, 'Doe, Jo']
print(orders.columns["amount"]["unit"])    # USD
```

Values are strings, exactly as written, so a decimal doesn't lose digits. An empty amount is `None`. The `type` of a column tells you what to convert it to:

```python
from decimal import Decimal

print(orders.columns["amount"]["type"])    # decimal(12,2)
amounts = [Decimal(row[2]) for row in orders.records if row[2] is not None]
print(sum(amounts))                        # 1050.50
```

For pandas: `pd.DataFrame(orders.records, columns=orders.header_cells)`.

Already have the bytes, from a request for example? Use `txtab.parse(data)`.

## Check a file

Does the data agree with what the file says about itself?

```python
print(doc.verified)                        # True
```

If somebody types the letter O instead of a zero, you learn which column it breaks and how:

```python
text = open("orders.txtab", encoding="utf-8").read()
broken = txtab.parse(text.replace("550.50", "55O.50").encode())

print(broken.verified)                     # False
for d in broken.diagnostics:
    print(d.line, d.code, d.detail)        # 6 type-mismatch amount decimal(12,2) has '55O.50'
```

The line is that of the description which the data breaks, here the one of `amount`.

`doc.ok` answers a different question: could the file be read at all? If not, `doc.error` says why.

## Describe a CSV you already have

```python
with open("export.csv", "w", encoding="utf-8") as f:
    f.write("id,price\n1,9.99\n2,12.50\n")

description = txtab.describe(open("export.csv", "rb").read(), "export.csv")
open("export.txtab", "w", encoding="utf-8").write(description)
```

This guesses the types and writes a small file next to the CSV. The CSV itself doesn't change. Look through the guesses, then add the units and notes that only you know.

## Write a file

```python
from txtab import NewTable, write_file

people = NewTable(
    "people",
    [
        {"name": "id", "type": "long"},
        {"name": "height", "type": "decimal(5,1)", "unit": "cm"},
    ],
    [["1", "172.5"], ["2", None]],
    {"primary-key": "id"},
)
write_file("people.txtab", [people], ["meta-source survey"])
```

Quotes, escapes and the mark for an empty value are chosen for you. If the rows don't fit in memory, pass a function that returns them from the start: it is called at least twice.

## Change a file

```python
editor = txtab.Editor(open("orders.txtab", "rb").read())
table = editor.table("orders")

table.rows[2]["amount"] = "75.00"
table.set_column("amount", description="With VAT")
table.rows.sort(key=lambda row: row["placed"], reverse=True)

open("orders.txtab", "wb").write(editor.bytes())
```

Comments, notes and the way other values are written stay as they were. A note moves together with its record.

## Make a database table

```python
script = txtab.script(doc, "postgres")
print(script.before[0])                    # the CREATE TABLE statement
print(script.notes)                        # what this database can't do

for statement in txtab.statements(doc, script):
    ...                                    # the same with INSERTs for the data, in the order to run
```

You can use `postgres`, `mysql`, `mariadb`, `mssql`, `oracle`, `clickhouse`, `duckdb` and `sqlite`. The library only gives you the statements and never runs them. To put each table in the schema that the file names, add `schemas=True`.

A file can also carry its own SQL. `txtab.sql_for(doc, "postgres")` gives it to you. Read it before you run it: a file may come from anyone.

## Also useful

| | |
| --- | --- |
| `doc.notes`, `doc.sql` | the notes and the SQL of the file |
| `orders.primary_key`, `orders.foreign_keys`, `orders.labels`, `orders.meta` | what the file says about a table |
| `orders.aggregates`, `orders.links`, `orders.parsed` | totals, links, and values converted by `parse-as` |
| `txtab.markdown(doc, "Orders")` | a page of documentation in Markdown |
| `txtab.peek(data)` | the description without the data |

## Learn more

- [The guide](https://txtab.dev/guide/) explains the format, and the [playground](https://txtab.dev/playground/) lets you try it in the browser.
- [The `txtab` command](https://github.com/boligolov/txtab-rust/blob/master/cli/README.md) works with files and databases from the terminal.
- Something is unclear or broken? [Open an issue](https://github.com/boligolov/txtab-python/issues).
- Want to change the library? See [CONTRIBUTING.md](https://github.com/boligolov/txtab-python/blob/master/CONTRIBUTING.md).

The format and the library are in beta: details may still change before 1.0. License: MIT.
