# txtab-python

Python library and command line for **Text Tables** (`.txtab`): plain text tables that describe themselves. CSV rows, plus system lines for types, units, totals, sources and relations.

- Specification and guide: [texttables.dev](https://texttables.dev), source in [boligolov/txtab](https://github.com/boligolov/txtab)
- Text Tables 0.1 (draft). No dependencies beyond the standard library. Python 3.10+.
- Conformance: passes all 204 fixtures of the shared corpus, `.txtab.zip` with Store, Deflate, BZIP2 and LZMA included.

## Install

```sh
pip install -e .            # from a checkout
pip install -e ".[test]"    # with pytest and pyyaml for the tests
```

## Use

```python
import txtab

f = txtab.load("shop.txtab")        # .txtab or .txtab.zip; opens reference= files and column directories
if not f.ok:
    print(f.doc.error)              # the first FAIL, with its line
for d in f.diagnostics:             # warnings (and the error), in file order
    print(d)

orders = f.doc.table("orders")
orders.rows, orders.rows_read       # declared and read
orders.meta["grain"]                # meta-grain
orders.aggregates["sum"]            # agg-sum, one value per physical column
[(c.name, c.type, c.attrs.get("unit")) for c in orders.columns]
orders.data.header, orders.data.records[:5]
```

Parsing bytes, without the file system:

```python
doc = txtab.parse(data)                       # Doc: recognized, ok, error, diagnostics, tables, …
applied = txtab.apply_sql(doc, "postgres-17")            # applied.statements: pre-data, then post-data, in file order
text = txtab.describe_csv(csv_text, "orders.csv")        # plain CSV → a .txtab that describes it
```

`apply_sql` takes `source=` for `sql-* <dialect> reference=<file>.sql` lines; `load()` keeps its own as `f.source`. A script that cannot be read is skipped with a `sql-reference-not-found` warning, which `load()` also adds to `f.diagnostics`.

Values are strings as written in the file (after CSV unquoting). Nulls are empty fields or the table's `null=` marker: `table.is_null(value)`. The parser never converts types or substitutes `default=`, as the spec requires.

## Command line

```sh
txtab verify FILE...              # errors and warnings; rows-mismatch and columns-mismatch fail; exit 1 on failure
txtab peek FILE                   # the system lines: the schema without the data (an archive: its ZIP comment)
txtab sql DIALECT FILE            # SQL for a database, in execution order [--section pre-data|post-data] [--strict]
txtab describe FILE.csv [-o OUT]  # describe a plain CSV/TSV as Text Tables
```

`python -m txtab` works the same without installing the script.

## Tests

The tests run the shared corpus in `texttables/fixtures` (a sibling checkout of [boligolov/txtab](https://github.com/boligolov/txtab)), or `$TXTAB_FIXTURES`:

```sh
pytest                              # every fixture is a test
python tests/fixtures_runner.py     # the same, as a report; optional filter: archive/
```

## Layout

| Module | What |
| --- | --- |
| `parse.py` | bytes → `Doc`: recognition, encodings, first line, blocks, records by count with recovery, columns, aggregates, notes, links, charts, SQL; the first FAIL stops it |
| `external.py` | Opens `reference=` files and `storage=columns` directories through a `Source` |
| `archive.py` | `.txtab.zip`: the main file, entries, the ZIP comment |
| `sql.py` | Statements for a target dialect |
| `describe.py` | CSV → `.txtab` |
| `errors.py` | The error-code registry of `spec/errors.md` |
| `cli.py` | `txtab` |

A TypeScript implementation lives in the specification repository (`website/src/lib/txtab`, used by the playground); a Go one in [txtab-golang](https://github.com/boligolov/txtab-golang). They follow the same structure.

## License

MIT
