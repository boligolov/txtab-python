"""Text Tables (.txtab): plain text tables that describe themselves.

>>> import txtab
>>> doc = txtab.load("orders.txtab")
>>> doc.ok, [t.name for t in doc.tables]
"""

from .ddl import script, sql_for
from .edit import Editor
from .errors import CODES, Diagnostic
from .parse import Doc, Table
from .reader import load, parse, parse_archive

__version__ = "1.0.0.dev0"
SPEC_VERSION = "1"

__all__ = ["CODES", "Diagnostic", "Doc", "Editor", "Table", "load", "parse", "parse_archive", "script", "sql_for"]
