# txtab-python

Python library and command line for **Text Tables** (`.txtab`): CSV that describes itself. The data stays plain text; lines with `#` above it say what the columns mean, their types, keys and notes.

- Specification and guide: [texttables.dev](https://texttables.dev), source in [boligolov/txtab](https://github.com/boligolov/txtab)
- Text Tables 1 (draft) with all its extensions: constraints, formats, analytics, sizes, links, archive.
- Python 3.10+, no dependencies. Drivers are needed only to reach a database other than SQLite.

## Install

```sh
pip install -e .                       # from a checkout
pip install -e ".[postgres,mysql]"     # with drivers; there is also duckdb
```

## Command line

```sh
txtab verify FILE...                   # check files, their data and the checksum files next to them
txtab peek FILE                        # the description without the data
txtab doc FILE [-o OUT.md]             # the description as a page of Markdown
txtab describe DATA.csv                # write DATA.txtab, which describes a CSV file without changing it

txtab dump DATABASE -o shop.txtab      # tables, their description and data; also writes shop.txtab.sha256
txtab restore shop.txtab DATABASE      # make the tables and fill them
txtab ddl DIALECT FILE [--data]        # print the SQL instead of running it
txtab sum FILE [-a md5]                # write a checksum file: sha256, or sha512, sha1, md5
```

`python -m txtab` works the same without installing the script.

### Backup and restore

```sh
txtab dump postgres://me@localhost/shop -o shop.txtab
txtab restore shop.txtab sqlite:copy.db
```

| | Address | dump | restore |
| --- | --- | --- | --- |
| SQLite | `sqlite:shop.db` | yes | yes |
| PostgreSQL | `postgres://user@host/shop` | yes | yes |
| MySQL, MariaDB | `mysql://user@host/shop`, `mariadb://…` | yes | yes |
| DuckDB | `duckdb:shop.duckdb` | | yes |
| SQL Server, Oracle, ClickHouse | | | as SQL: `txtab ddl mssql shop.txtab --data` |

Leave the password out of the address: `PGPASSWORD`, `~/.pgpass` and `MYSQL_PWD` work as usual.

- **What does not fit is reported.** Views, triggers, functions, `CHECK`, partial indexes and the like are not in the file; `dump` lists them, and `restore` lists what the new database cannot do. For a complete copy of a database use its own tools.
- **Names** in a file are letters, digits and `_`. A column called `First Name` becomes `First_Name`, and keeps the old name as its title.
- **A value that does not fit its type**, such as `infinity` in a date, is kept as the database shows it, and its column becomes a text with the type of the database next to it.
- **`restore` checks first.** It stops when a checksum differs or `verify` would fail; `--force` goes on.
- **`restore` never drops or changes a table.** If something fails, everything is undone, except in MySQL and MariaDB, which cannot undo `CREATE TABLE`.
- **SQL written in the file** runs only with `--run-sql`: a file may come from anyone.
- `dump` needs little memory for a table of any size; the other commands load the whole file.

### Checksums

`shop.txtab.sha256` is what `sha256sum` writes, so `sha256sum -c shop.txtab.sha256` checks it too. It lists the `.txtab` and every file it refers to.

## Library

```python
import txtab

doc = txtab.load("orders.txtab")       # .txtab or .txtab.zip, with the files it refers to
doc.ok, doc.error                      # readable? if not, why
doc.verified, doc.diagnostics          # what `txtab verify` says

t = doc.table("orders")
t.header_cells, t.records              # texts as written; a null is None
t.columns["amount"]["unit"]            # attributes of a column line
t.primary_key, t.foreign_keys, t.labels, t.meta
t.aggregates, t.links, t.parsed        # from the extensions
doc.notes, doc.sql

txtab.parse(data)                      # the same from bytes
```

Values are not converted: `type` of a column says what they are, and `parsed` has what `parse-as` asks for.

Changing a file keeps the rest of it: comments, notes, unknown lines, the way values are written.

```python
e = txtab.Editor(open("orders.txtab", "rb").read())
t = e.table("orders")
t.rows.sort(key=lambda r: r["id"])                     # an ordinary list; notes and comments move with their records
t.rows[0]["amount"] = "5.00"
t.set_column("amount", unit="USD", description="With VAT")
open("orders.txtab", "wb").write(e.bytes())            # rows=, order= and aggregates are corrected or dropped
```

SQL for a database, without running it:

```python
txtab.sql_for(doc, "postgres")                 # what is written in the file for this database
txtab.sql_for(doc, "postgres", "sql-dql")      # only the queries

s = txtab.script(doc, "postgres")              # CREATE TABLE from the description, with the file's own SQL in its place
s.before, s.after, s.notes             # statements before and after the data, and what the database cannot do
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
| `ddl.py`, `connect.py`, `dump.py`, `restore.py` | Databases |
| `document.py`, `sums.py`, `cli.py` | Markdown, checksums, the `txtab` command |
| `data/` | `core.json`, `extensions.json`, `ddl.json`: copies from the specification, which the code is driven by |
