"""pytest entry point for the shared corpus; each fixture is one test."""

import os

import pytest

from fixtures_runner import ROOT, check, load_manifest

if not os.path.exists(os.path.join(ROOT, "fixtures.yaml")):  # pragma: no cover
    pytest.skip(f"fixtures not found at {ROOT}; set TXTAB_FIXTURES", allow_module_level=True)

KINDS, ENTRIES = load_manifest()


def test_error_kinds_match_registry():
    from txtab import CODES

    assert sorted(KINDS) == sorted(CODES)


@pytest.mark.parametrize("entry", [e for e in ENTRIES if not e.get("superseded_by")], ids=lambda e: e["id"])
def test_fixture(entry):
    status, msgs = check(entry)
    if status == "gap":
        pytest.skip("; ".join(msgs))
    assert status == "pass", "\n".join(msgs)
