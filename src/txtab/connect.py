"""Databases by their address: sqlite:shop.db, duckdb:shop.duckdb, postgres://user@host/shop, mysql://user@host/shop, mariadb://…

The drivers are not dependencies: psycopg, PyMySQL and duckdb are imported when they are needed. A password that is not
in the address is taken as the database's own programs take it: PGPASSWORD and ~/.pgpass, MYSQL_PWD.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from typing import Any
from urllib.parse import unquote, urlsplit

from .ddl import quote as name
from .ddl import text as literal

__all__ = ["ConnectError", "Database", "connect", "literal", "name"]

DRIVERS = {"postgres": "psycopg", "mysql": "pymysql", "mariadb": "pymysql", "duckdb": "duckdb"}
PACKAGES = {"psycopg": "psycopg[binary]", "pymysql": "PyMySQL", "duckdb": "duckdb"}


class ConnectError(Exception):
    """No such database, or no driver for it."""


class Database:
    """The few things that are needed from a connection. Statements run as they are; nothing is committed by itself."""

    def __init__(self, dialect: str, connection: Any, title: str):
        self.dialect, self.connection, self.title = dialect, connection, title
        self.cursor = connection.cursor() if dialect != "duckdb" else connection

    def execute(self, sql: str) -> None:
        self.cursor.execute(sql)
        while self.dialect in ("mysql", "mariadb") and self.cursor.nextset():
            pass   # a script of several statements: an error of a later one comes here

    def query(self, sql: str) -> list[tuple]:
        self.cursor.execute(sql)
        return list(self.cursor.fetchall())

    def stream(self, sql: str) -> Iterator[tuple]:
        """Records one by one, without loading them all."""
        if self.dialect == "postgres":
            with self.connection.cursor("txtab") as c:
                c.itersize = 5000
                c.execute(sql)
                yield from c
        elif self.dialect in ("mysql", "mariadb"):
            from pymysql.cursors import SSCursor
            with self.connection.cursor(SSCursor) as c:
                c.execute(sql)
                yield from c
        else:
            c = self.connection.cursor()
            try:
                c.execute(sql)
                while part := c.fetchmany(5000):
                    yield from part
            finally:
                c.close()

    def begin(self) -> None:
        self.execute("start transaction" if self.dialect in ("mysql", "mariadb") else "begin transaction" if self.dialect != "postgres" else "begin")

    def commit(self) -> None:
        self.execute("commit")

    def rollback(self) -> None:
        self.execute("rollback")

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


def connect(address: str, create: bool = False) -> Database:
    """Opens a database. `create`: a SQLite or DuckDB file that is not there is made."""
    kind, sep, rest = address.partition(":")
    kind = {"postgresql": "postgres"}.get(kind.lower(), kind.lower())
    if not sep or kind not in ("sqlite", *DRIVERS):
        raise ConnectError("the address has to start with sqlite:, duckdb:, postgres://, mysql:// or mariadb://")
    try:
        if kind in ("sqlite", "duckdb"):
            path = rest.removeprefix("//")
            if not path or not create and not os.path.isfile(path):
                raise ConnectError(f"no file {path}")
            if kind == "sqlite":
                return Database(kind, sqlite3.connect(path, isolation_level=None), os.path.basename(path))
            return Database(kind, _driver(kind).connect(path), os.path.basename(path))
        u = urlsplit(address)
        title = unquote(u.path.strip("/"))
        if kind == "postgres":
            c = _driver(kind).connect(address if address.startswith("postgres") else f"{kind}:{rest}", autocommit=True)
            return Database(kind, c, title or c.info.dbname)
        if not title:
            raise ConnectError("the address has to name a database: mysql://user@host/shop")
        my = _driver(kind)
        c = my.connect(host=u.hostname or "localhost", port=u.port or 3306, user=unquote(u.username or "") or None, password=unquote(u.password) if u.password else os.environ.get("MYSQL_PWD", ""),
                       database=title, autocommit=True, charset="utf8mb4", client_flag=my.constants.CLIENT.MULTI_STATEMENTS)
        return Database(kind, c, title)
    except ConnectError:
        raise
    except Exception as e:   # each driver has its own errors
        raise ConnectError(str(e).strip()) from e


def _driver(kind: str):
    import importlib
    try:
        return importlib.import_module(DRIVERS[kind])
    except ImportError:
        raise ConnectError(f"{kind} needs a driver: pip install {PACKAGES[DRIVERS[kind]]}") from None
