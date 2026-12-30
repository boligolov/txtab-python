"""Text Tables (.txtab): plain text tables that describe themselves.

>>> import txtab
>>> doc = txtab.load("orders.txtab")
>>> doc.ok, [t.name for t in doc.tables]
"""

from .ddl import DdlError, Script, matches, script, sql_for, statements
from .describe import describe
from .document import markdown
from .edit import Editor
from .errors import CODES, Diagnostic
from .parse import Doc, Table
from .reader import load, parse, parse_archive, peek
from .write import NewTable, WriteError, identifier, write_file, write_tables

__version__ = "1.0.0.dev0"
SPEC_VERSION = "1"

__all__ = ["CODES", "DdlError", "Diagnostic", "Doc", "Editor", "NewTable", "Script", "Table", "WriteError", "describe", "identifier", "load", "markdown", "matches",
           "parse", "parse_archive", "peek", "script", "sql_for", "statements", "write_file", "write_tables"]
