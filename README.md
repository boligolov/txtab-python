# txtab-python

Python library for **Text Tables** (`.txtab`), CSV that describes itself. It reads all of Text Tables 1 (draft) with its extensions, checks files, writes new ones, changes existing ones, and makes SQL tables from them. It never runs SQL, and needs nothing but Python 3.10+.

- Specification and guide: [texttables.dev](https://texttables.dev), source in [boligolov/txtab](https://github.com/boligolov/txtab)
- The `txtab` command, with backup and restore of databases, is in [txtab-rust](https://github.com/boligolov/txtab-rust).

```sh
pip install -e .                       # from a checkout
```

## Read and check

```python
import txtab

doc = txtab.load("orders.txtab")       # .txtab or .txtab.zip, with the files it refers to
doc.ok, doc.error                      # readable? if not, why
doc.verified, doc.diagnostics          # does it break its own description, and where

t = doc.table("orders")
t.header_cells, t.records              # texts as written; a null is None
t.columns["amount"]["unit"]            # attributes of a column line
t.primary_key, t.foreign_keys, t.labels, t.meta
t.aggregates, t.links, t.parsed        # from the extensions
doc.notes, doc.sql

txtab.parse(data)                      # the same from bytes
txtab.peek(data)                       # the description without the data, as it is written
txtab.markdown(doc, "Orders")          # the description as a page for people
```

Values are not converted: `type` of a column says what they are, and `parsed` has what `parse-as` asks for.

## Write

```python
from txtab import NewTable, write_file

orders = NewTable("orders", [
    {"name": "id", "type": "long"},
    {"name": "amount", "type": "decimal(12,2)", "unit": "USD"},
], [["1", "5.00"], ["2", None]], {"primary-key": "id"})
write_file("orders.txtab", [orders], ["meta-source crm export"])    # or .txtab.zip
```

Null markers, escapes and quotes are chosen by the data. For data that does not fit in memory, give a function instead of the list: it is called at least twice, and returns the records from the start.

`txtab.describe(data, "orders.csv")` gives the text of a `.txtab` that describes a CSV file next to it, without changing the CSV.

## Change

Changing a file keeps the rest of it: comments, notes, unknown lines, the way values are written.

```python
e = txtab.Editor(open("orders.txtab", "rb").read())
t = e.table("orders")
t.rows.sort(key=lambda r: r["id"])                     # an ordinary list; notes and comments move with their records
t.rows[0]["amount"] = "5.00"
t.set_column("amount", unit="USD", description="With VAT")
open("orders.txtab", "wb").write(e.bytes())            # rows=, order= and aggregates are corrected or dropped
```

## SQL

```python
txtab.sql_for(doc, "postgres")                 # what is written in the file for this database
txtab.sql_for(doc, "postgres", "sql-dql")      # only the queries

s = txtab.script(doc, "postgres")              # CREATE TABLE from the description, with the file's own SQL in its place
txtab.script(doc, "postgres", schemas=True)     # each table in its schema=; without it they go where the connection points
s.before, s.after, s.notes                     # statements before and after the data, and what the database cannot do
for q in txtab.statements(doc, s): ...         # the same with INSERT statements for the data, in the order to run them
```

Dialects: postgres, mysql, mariadb, mssql, oracle, clickhouse, duckdb, sqlite. A file may come from anyone: look at `doc.sql` before you run what is written in it.

## Vocabularies

The code is driven by the vocabularies of the specification: [core.json](https://texttables.dev/spec/core.json), [extensions.json](https://texttables.dev/spec/extensions.json) and [ddl.json](https://texttables.dev/spec/ddl.json). Copies of them are in `src/txtab/data`. To take new versions when the specification changes:

```sh
scripts/fetch-spec.sh
powershell -ExecutionPolicy Bypass -File scripts/fetch-spec.ps1   # Windows
```

## Tests

```sh
pip install -e ".[test]"
pytest
```

They run the fixtures of the specification from `../texttables`, or from `$TXTAB_SPEC`.

## Layout

| Module | What |
| --- | --- |
| `parse.py`, `extensions.py`, `archive.py`, `reader.py` | Bytes to `Doc`: the core, the extensions, archives, `parse()` and `load()` |
| `write.py`, `edit.py`, `describe.py` | A new file, a changed file, a description of a CSV |
| `ddl.py` | SQL |
| `document.py` | Markdown |
| `data/` | `core.json`, `extensions.json`, `ddl.json`: the vocabularies, updated by `scripts/fetch-spec` |
