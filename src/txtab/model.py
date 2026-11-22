"""The parsed form of a Text Tables document."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .errors import WARN, Diagnostic


@dataclass
class Column:
    line: int
    attrs: dict[str, str]
    name: Optional[str]
    title: Optional[str]
    index: Optional[int]
    type: Optional[str]
    formula: Optional[str]
    computed: bool
    materialized: bool
    cell: Optional[int] = None
    """Bound physical position in the data (header cell or index), when known."""

    @property
    def physical(self) -> bool:
        return not self.computed or self.materialized


@dataclass
class Note:
    line: int
    attrs: dict[str, str]
    text: str
    col: Optional[str]
    row: Optional[str]
    key: Optional[str]
    target: str
    """file, table, column, row or cell."""
    resolved_row: Optional[int] = None
    resolved_col: Optional[int] = None
    resolved: Optional[bool] = None
    """None: not checked (data not opened)."""


@dataclass
class Link:
    line: int
    attrs: dict[str, str]
    href: str
    col: str
    row: Optional[str]
    key: Optional[str]
    resolved_row: Optional[int] = None
    resolved_col: Optional[int] = None
    resolved: Optional[bool] = None


@dataclass
class Chart:
    line: int
    engine: Optional[str]
    """None for the compact form, 'vega' (or another engine) for chart-<engine>."""
    attrs: dict[str, str]
    type: Optional[str]
    name: Optional[str]
    payload: Optional[str]
    known: bool


@dataclass
class SqlLine:
    line: int
    section: str
    """pre-data, post-data or dql."""
    token: str
    dialect: str
    version: Optional[str]
    known: bool
    statement: str
    """The inline statement; '' when the line names a script with reference=."""
    table: int
    """Zero-based table index, -1 for the file block."""
    reference: Optional[str] = None
    """The .sql file named by reference=, or None for an inline statement."""


@dataclass
class TableData:
    header: Optional[list[str]]
    records: list[list[str]]
    """Raw field values after CSV unquoting."""


@dataclass
class Table:
    index: int
    line: int
    keys: dict[str, str]
    name: Optional[str]
    rows: int
    header: int
    delim: str
    quote: str
    null_marker: Optional[str]
    encoding: str
    reference: Optional[str]
    storage: str
    section_size: Optional[int]
    data_size: Optional[int]
    columns_declared: Optional[int]
    meta: dict[str, str] = field(default_factory=dict)
    columns: list[Column] = field(default_factory=list)
    aggregates: dict[str, list[str]] = field(default_factory=dict)
    notes: list[Note] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    charts: list[Chart] = field(default_factory=list)
    sql: list[SqlLine] = field(default_factory=list)
    data: Optional[TableData] = None
    """Inline data, or external data once opened."""
    rows_read: Optional[int] = None
    width: Optional[int] = None
    """Physical column count seen in the data."""
    data_line: Optional[int] = None

    @property
    def label(self) -> str:
        return self.name if self.name is not None else f"#{self.index}"

    def is_null(self, v: str) -> bool:
        return v == "" or (self.null_marker is not None and v == self.null_marker)


@dataclass
class SystemLine:
    line: int
    text: str
    keyword: str
    """'texttables' for line 1, '--' for comments, else the keyword."""
    table: int


@dataclass
class Doc:
    recognized: bool = False
    ok: bool = False
    error: Optional[Diagnostic] = None
    diagnostics: list[Diagnostic] = field(default_factory=list)
    """Warnings (and the error, last) in the order found."""
    prefix: Optional[str] = None
    version: Optional[str] = None
    encoding: Optional[str] = None
    """Effective encoding of the file: the BOM's, or encoding= (default UTF-8)."""
    bom: Optional[str] = None
    first_line: dict[str, str] = field(default_factory=dict)
    meta: dict[str, str] = field(default_factory=dict)
    notes: list[Note] = field(default_factory=list)
    sql: list[SqlLine] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)
    system_lines: list[SystemLine] = field(default_factory=list)
    """Every line except data records, in file order: what an archive comment is made of."""
    line_count: int = 0

    @property
    def warnings(self) -> list[Diagnostic]:
        return [d for d in self.diagnostics if d.severity == WARN]

    def table(self, name_or_index) -> Optional[Table]:
        for t in self.tables:
            if t.name == name_or_index:
                return t
        if isinstance(name_or_index, int) and 0 <= name_or_index < len(self.tables):
            return self.tables[name_or_index]
        return None
