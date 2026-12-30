import os
import pathlib

SPEC = pathlib.Path(os.environ.get("TXTAB_SPEC", pathlib.Path(__file__).resolve().parents[2] / "texttables"))
"""A checkout of the specification: its fixtures/ and spec/."""
