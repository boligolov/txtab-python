# Contributing

Bug reports and questions are as welcome as code: [open an issue](https://github.com/boligolov/txtab-python/issues). A small file that shows the problem helps most.

What the format means is decided in the [specification](https://github.com/boligolov/txtab). If you would like the format itself to change, open the issue there.

## Get the code

The tests use the files of the specification, so keep the two repositories side by side:

```sh
git clone https://github.com/boligolov/txtab texttables
git clone https://github.com/boligolov/txtab-python
cd txtab-python
```

If the specification is somewhere else, put its path in `TXTAB_SPEC`.

## Tests

```sh
pip install -e ".[test]"
pytest
```

## Layout

| Module | What |
| --- | --- |
| `parse.py`, `extensions.py`, `archive.py`, `reader.py` | Bytes to `Doc`: the core, the extensions, archives, `parse()` and `load()` |
| `write.py`, `edit.py`, `describe.py` | A new file, a changed file, a description of a CSV |
| `ddl.py` | SQL |
| `document.py` | Markdown |
| `data/` | `core.json`, `extensions.json`, `ddl.json`: the vocabularies, updated by `scripts/fetch-spec` |

## Vocabularies

The code is driven by the vocabularies of the specification: [core.json](https://txtab.dev/spec/core.json), [extensions.json](https://txtab.dev/spec/extensions.json) and [ddl.json](https://txtab.dev/spec/ddl.json). Copies of them are in `src/txtab/data`. To take new versions when the specification changes:

```sh
scripts/fetch-spec.sh
powershell -ExecutionPolicy Bypass -File scripts/fetch-spec.ps1   # Windows
```
