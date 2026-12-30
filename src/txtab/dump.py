"""A database -> .txtab: the tables, their description, their data.

SQLite needs nothing else; PostgreSQL needs psycopg, MySQL and MariaDB need PyMySQL. The database is only read, in one
transaction, so all tables are from the same moment. What the format cannot say is counted in `Dump.left_out`.
"""

from __future__ import annotations

import base64
import datetime as dt
import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Optional

from .connect import Database, literal, name
from .write import NewTable, identifier


class DumpError(Exception):
    """The database cannot be dumped."""


@dataclass
class Dump:
    dialect: str
    lines: list[str] = field(default_factory=list)
    """System lines of the file block."""
    tables: list[NewTable] = field(default_factory=list)
    left_out: Counter = field(default_factory=Counter)
    """What is in the database and not in the file. Complete when the tables are written."""


def dump(db: Database, only: Optional[Iterable[str]] = None, schema: Optional[str] = None, data: bool = True) -> Dump:
    """Reads the catalogue; the data is read when the tables are written. `db` stays open until then."""
    readers = {"postgres": _Postgres, "mysql": _MySQL, "mariadb": _MySQL, "sqlite": _SQLite}
    if db.dialect not in readers:
        raise DumpError(f"no dump for {db.dialect}; there is one for {', '.join(readers)}")
    if schema is not None and db.dialect != "postgres":
        raise DumpError("a schema is for PostgreSQL; elsewhere the address names the database")
    return readers[db.dialect](db, None if only is None else list(only), schema or "public", data).out


class _Reader:
    def __init__(self, db: Database, only: Optional[list[str]], schema: str, data: bool):
        self.db, self.schema, self.data = db, schema, data
        self.out = Dump(db.dialect)
        self.no = self.out.left_out
        now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.out.lines += [f"meta-source {db.dialect} {db.title}", f"meta-exported {now}", "meta-tool txtab"]
        self.begin()
        there = self.names()
        missing = [n for n in only or [] if n not in there]
        if missing:
            raise DumpError(f"no table {', '.join(missing)}")
        self.chosen = [n for n in there if only is None or n in only]
        used: set[str] = set()
        self.table_name = {n: identifier(n, used) for n in self.chosen}
        self.column_name: dict[str, dict[str, str]] = {}
        for n in self.chosen:
            taken: set[str] = set()
            self.column_name[n] = {c: identifier(c, taken) for c in self.column_names(n)}
        for n in self.chosen:
            if self.table_name[n] != n:
                self.no[f"name of table {n}, now {self.table_name[n]}"] += 1
            self.out.tables.append(self.table(n))
        self.no += Counter()   # drops the zeros

    def q(self, sql: str) -> list[tuple]:
        return self.db.query(sql)

    def begin(self) -> None: ...

    def names(self) -> list[str]:
        raise NotImplementedError

    def column_names(self, table: str) -> list[str]:
        raise NotImplementedError

    def table(self, table: str) -> NewTable:
        raise NotImplementedError

    def one_line(self, s: Optional[str]) -> Optional[str]:
        """A description stands on one line."""
        if s and re.search(r"[\r\n]", s):
            self.no["line breaks in a description"] += 1
            s = " ".join(s.split())
        return s or None

    def enum(self, labels: Optional[list[str]]) -> Optional[str]:
        if labels is None:
            return None
        if any(re.search(r"[|\r\n]", x) for x in labels):
            self.no["list of values with | or a line break"] += 1
            return None
        return "|".join(labels)

    def keys(self, table: str, columns: Iterable[str]) -> str:
        return ",".join(self.column_name[table][c] for c in columns)

    def foreign_key(self, table: str, columns: list[str], target: str, target_columns: list[str], on_delete: Optional[str], on_update: bool) -> list[str]:
        if target not in self.table_name:
            self.no["foreign key to a table that is not in the file"] += 1
            return []
        if on_update:
            self.no["ON UPDATE of a foreign key"] += 1
        end = f" on-delete={on_delete}" if on_delete and on_delete != "no-action" else ""
        return [f"foreign-key columns={self.keys(table, columns)} references={self.table_name[target]}.{self.keys(target, target_columns)}{end}"]

    def new(self, table: str, columns: list[dict], attrs: dict, lines: list[str], rows: Callable[[], Iterable]) -> NewTable:
        """`columns` have, besides the attributes: `column`, the name in the database; `native`, the type there;
        and `fallback`, attributes for a column with a value that does not fit its type."""
        for c in columns:
            c["name"] = self.column_name[table][c["column"]]
            if c["name"] != c["column"]:
                c["title"] = c["column"]
                self.no["name of a column, kept as its title"] += 1

        def downgrade(i: int, v: str) -> None:
            c = columns[i]
            if "fallback" not in c:
                raise DumpError(f"{table}.{c['column']}: {v[:40]!r} cannot be written as {c['type']}")
            self.no[f"{table}.{c['column']}: a value is no {c['type']} ({v[:30]!r}), kept as the database shows it"] += 1
            for k in ("unsigned", "expr"):
                c.pop(k, None)
            c.update(c.pop("fallback"))
            if c.get("native"):
                c["sql-type"] = f"{self.db.dialect} {c['native']}"
        return NewTable(self.table_name[table], columns, rows if self.data else lambda: (), attrs, lines, downgrade)


# ---- PostgreSQL

PG = {"integer": "int", "bigint": "long", "smallint": "short", "text": "string", "double precision": "double", "real": "float", "boolean": "boolean",
      "date": "date", "uuid": "uuid", "jsonb": "json", "bytea": "binary", "numeric": "decimal", "time without time zone": "time",
      "timestamp without time zone": "datetime", "timestamp with time zone": "datetimetz"}
PG_LITERAL = re.compile(r"^\(?('([^']|'')*'::[a-z_.\" \[\]]+(\(\d+(,\d+)?\))?|-?[0-9.]+|true|false|ARRAY\[\].*)\)?(::[a-z_. \[\]]+)?$")


def pg_type(f: str, enum: bool) -> tuple[str, bool]:
    """-> type, and whether the type of the database has to be kept too"""
    b, arr = (f[:-2], "[]") if f.endswith("[]") else (f, "")
    if enum:
        return "string" + arr, True
    if b == "json":
        return "json" + arr, True
    if b in PG:
        return PG[b] + arr, False
    m = re.fullmatch(r"(character varying|numeric|character|timestamp|time)\((\d+)(?:,(-?\d+))?\)( with(?:out)? time zone)?", b)
    if m and m[1].startswith("character"):
        return f"string({m[2]}){arr}", m[1] == "character"
    if m and m[1] == "numeric":
        return (f"decimal{arr}", True) if int(m[3]) < 0 or int(m[3]) > int(m[2]) else (f"decimal({m[2]},{m[3]}){arr}", False)
    if m and not (m[1] == "time" and m[4] == " with time zone"):
        return {"time": "time", "timestamp": "datetime"}[m[1]] + ("tz" if m[4] == " with time zone" else "") + f"({m[2]}){arr}", False
    return "string" + arr, True


class _Postgres(_Reader):
    def begin(self) -> None:
        x = self.db.execute
        x("begin isolation level repeatable read, read only")
        for s in ("timezone='UTC'", "datestyle='ISO'", "intervalstyle='iso_8601'", "extra_float_digits=1", "bytea_output='hex'", f"search_path={name(self.schema, 'postgres')}"):
            x("set local " + s)
        if not self.q(f"select 1 from pg_namespace where nspname={literal(self.schema, 'postgres')}"):
            raise DumpError(f"no schema {self.schema}")
        self.ns = f"(select oid from pg_namespace where nspname={literal(self.schema, 'postgres')})"
        self.enums = dict(self.q("select t.oid::regtype::text, array_agg(enumlabel::text order by enumsortorder) from pg_enum join pg_type t on t.oid=enumtypid group by 1"))
        for what, kind in (("view", "'v'"), ("materialized view", "'m'"), ("foreign table", "'f'")):
            self.no[what] += self.q(f"select count(*) from pg_class where relkind={kind} and relnamespace={self.ns}")[0][0]
        own = "not exists(select 1 from pg_depend d where d.objid={}.oid and d.deptype='e')"
        self.no["trigger"] += self.q(f"select count(*) from pg_trigger t join pg_class c on c.oid=tgrelid where not tgisinternal and relnamespace={self.ns}")[0][0]
        self.no["function"] += self.q(f"select count(*) from pg_proc p where pronamespace={self.ns} and {own.format('p')}")[0][0]
        self.no["row security policy"] += self.q(f"select count(*) from pg_policy join pg_class c on c.oid=polrelid where relnamespace={self.ns}")[0][0]
        self.no["table in another schema"] += self.q(f"""select count(*) from pg_class c join pg_namespace n on n.oid=relnamespace where relkind in ('r','p') and not relispartition
            and nspname not in ('pg_catalog','information_schema') and nspname !~ '^pg_' and n.oid<>{self.ns}""")[0][0]

    def names(self) -> list[str]:
        line = self.out.lines.append
        for n, in self.q("select extname from pg_extension where extname<>'plpgsql' order by 1"):
            line(f"sql-pre-data postgres CREATE EXTENSION IF NOT EXISTS {name(n, 'postgres')}")
        own = f"typnamespace={self.ns} and not exists(select 1 from pg_depend d where d.objid=t.oid and d.deptype='e')"
        for n, in self.q(f"select t.oid::regtype::text from pg_type t where typtype='e' and {own} order by 1"):
            line(f"sql-pre-data postgres CREATE TYPE {n} AS ENUM ({', '.join(literal(x, 'postgres') for x in self.enums.get(n, []))})")
        for n, base, needed, default, checks in self.q(f"""select t.oid::regtype::text, format_type(typbasetype,typtypmod), typnotnull, typdefault,
                (select string_agg(pg_get_constraintdef(c.oid), ' ' order by conname) from pg_constraint c where contypid=t.oid and contype='c') from pg_type t where typtype='d' and {own} order by t.oid"""):
            s = f"CREATE DOMAIN {n} AS {base}" + (f" DEFAULT {default}" if default else "") + (" NOT NULL" if needed else "") + (f" {checks}" if checks else "")
            line("sql-pre-data postgres " + " ".join(s.splitlines()))
        for n, in self.q(f"select t.oid::regtype::text from pg_type t left join pg_class c on c.oid=typrelid where (typtype='r' or typtype='c' and c.relkind='c') and {own} order by 1"):
            self.no[f"type {n}"] += 1
        self.oid, self.about = {}, {}
        for oid, n, kind, about in self.q(f"""select c.oid, relname::text, relkind::text, obj_description(c.oid,'pg_class') from pg_class c where relkind in ('r','p') and not relispartition
                and relnamespace={self.ns} and not exists(select 1 from pg_depend d where d.objid=c.oid and d.deptype='e') order by relname"""):
            self.oid[n], self.about[n] = oid, (kind, about)
        self.name_of = {o: n for n, o in self.oid.items()}
        self.att: dict[int, dict[int, str]] = {}
        self.cols: dict[int, list] = {}
        for r in self.q(f"""select attrelid, attnum, attname::text, format_type(atttypid,atttypmod), attnotnull, pg_get_expr(adbin,adrelid), attidentity::text, attgenerated::text,
                col_description(attrelid,attnum) from pg_attribute join pg_class c on c.oid=attrelid and relkind in ('r','p') and relnamespace={self.ns}
                left join pg_attrdef on adrelid=attrelid and adnum=attnum where attnum>0 and not attisdropped order by attrelid, attnum"""):
            self.att.setdefault(r[0], {})[r[1]] = r[2]
            self.cols.setdefault(r[0], []).append(r[2:])
        self.cons: dict[int, list] = {}
        for r in self.q("""select conrelid, contype::text, conkey, confrelid, confkey, confdeltype::text, confupdtype::text from pg_constraint
                where contype in ('p','f','c','x') and conrelid<>0 order by conrelid, contype, conkey, confrelid::regclass::text, confkey"""):
            self.cons.setdefault(r[0], []).append(r[1:])
        self.idx: dict[int, list] = {}
        for r in self.q("""select indrelid, indisunique, string_to_array(indkey::text,' ')::int[], indpred is null and indexprs is null and indnatts=indnkeyatts
                and coalesce(to_jsonb(i)->>'indnullsnotdistinct','false')='false'
                and (select amname from pg_am a join pg_class x on x.relam=a.oid where x.oid=indexrelid)='btree' and not exists(select 1 from unnest(indoption) o where o<>0)
                and not exists(select 1 from unnest(indclass) o join pg_opclass p on p.oid=o where not opcdefault) from pg_index i where not indisprimary
                order by indrelid, indisunique desc, indkey::text, indexrelid"""):
            self.idx.setdefault(r[0], []).append(r[1:])
        return list(self.oid)

    def column_names(self, table: str) -> list[str]:
        return [c[0] for c in self.cols.get(self.oid[table], [])]

    def table(self, table: str) -> NewTable:
        oid, (kind, about) = self.oid[table], self.about[table]
        cons = self.cons.get(oid, [])
        pk = [self.att[oid][n] for c in cons if c[0] == "p" for n in c[1]]
        self.no["partitioning of a table"] += kind == "p"
        columns = []
        for col, f, needed, default, identity, generated, desc in self.cols.get(oid, []):
            labels = self.enums.get(f.removesuffix("[]"))
            typ, keep = pg_type(f, labels is not None)
            c: dict[str, Any] = {"column": col, "native": f, "type": typ, "required": needed and col not in pk, "enum": self.enum(labels), "description": self.one_line(desc)}
            c["identity"] = bool(identity) or (default or "").startswith("nextval")
            if keep:
                c["sql-type"] = f"postgres {f}"
            q = name(col, "postgres")
            if typ.endswith("[]"):
                c["expr"] = f"to_jsonb({q})::text"
            elif typ == "binary":
                c["expr"] = rf"replace(encode({q},'base64'),E'\n','')"
            elif typ.startswith("datetimetz"):
                c["expr"] = f"replace(replace({q}::text,' ','T'),'+00','Z')"
            elif typ.startswith("datetime"):
                c["expr"] = f"replace({q}::text,' ','T')"
            c["fallback"] = {"type": "string"}
            if generated:
                self.no["expression of a generated column"] += 1
            elif default and not c["identity"]:
                self.default(c, default, f, labels is not None)
            columns.append(c)
        lines = []
        for t, ck, fr, fk, dl, up in cons:
            if t == "c":
                self.no["CHECK"] += 1
            elif t == "x":
                self.no["EXCLUDE"] += 1
            elif t == "f":
                names = [self.att[oid][n] for n in ck]
                lines += self.foreign_key(table, names, self.name_of.get(fr, ""), [self.att[fr][n] for n in fk] if fr in self.name_of else [],
                                          {"r": "restrict", "c": "cascade", "n": "set-null", "d": "set-default"}.get(dl), up != "a")
        for unique, ik, plain in self.idx.get(oid, []):
            if plain:
                lines.append(f"{'unique' if unique else 'index'} columns=" + self.keys(table, (self.att[oid][n] for n in ik)))
            else:
                self.no["unique index on a part of the records or an expression" if unique else "index of another kind"] += 1

        def rows() -> Iterator[tuple]:
            what = ", ".join(c.get("expr") or f"{name(c['column'], 'postgres')}::text" for c in columns)
            # a bare name would be the text that is selected, and 10 would come before 2
            order = f" order by {', '.join(name(table, 'postgres') + '.' + name(c, 'postgres') for c in pk)}" if pk else ""
            return self.db.stream(f"select {what} from {name(table, 'postgres')}{order}")
        return self.new(table, columns, {"primary-key": self.keys(table, pk) or None, "description": self.one_line(about)}, lines, rows)

    def default(self, c: dict, d: str, f: str, enum: bool) -> None:
        if d in ("now()", "CURRENT_TIMESTAMP"):
            c["default-by"] = "now"
        elif d == "CURRENT_DATE":
            c["default-by"] = "today"
        elif d == "gen_random_uuid()":
            c["default-by"] = "uuid"
        elif d.startswith("NULL::"):
            pass
        elif PG_LITERAL.match(d):
            c["default"] = self.q(rf"select replace(encode({d},'base64'),E'\n','')" if c["type"] == "binary" else f"select to_jsonb({d}::{f})#>>'{{}}'")[0][0]
        else:
            self.no["default " + re.sub(r"\d+", "N", " ".join(d.split()))[:60]] += 1


# ---- MySQL and MariaDB

MY = {"tinyint(1)": "boolean", "tinyint": "byte", "smallint": "short", "int": "int", "bigint": "long", "double": "double", "float": "float", "longtext": "string",
      "longblob": "binary", "date": "date", "json": "json", "uuid": "uuid"}


def my_type(t: str) -> tuple[str, bool, bool]:
    """-> type, unsigned, and whether the type of the database has to be kept too"""
    b = t.lower().removesuffix(" zerofill")
    b, unsigned = (b[:-9], True) if b.endswith(" unsigned") else (b, False)
    if b != "tinyint(1)" or unsigned:
        b = re.sub(r"^((?:tiny|small|medium|big)?int)\(\d+\)$", r"\1", b)   # the width is for showing only
    if b in MY and not (unsigned and b in ("double", "float")):
        return MY[b], unsigned, False
    m = re.fullmatch(r"(varchar|decimal|varbinary|datetime|time|timestamp|char|binary)(?:\((\d+)(?:,(\d+))?\))?", b)
    if m and not unsigned:
        n = m[2] or "0"
        return {"varchar": (f"string({n})", False, False), "decimal": (f"decimal({n},{m[3] or 0})", False, False), "varbinary": (f"binary({n})", False, False),
                "datetime": (f"datetime({n})", False, False), "time": (f"time({n})", False, False), "timestamp": (f"datetimetz({n})", False, True),
                "char": (f"string({n})", False, True), "binary": (f"binary({n})", False, True)}[m[1]]
    if b == "mediumint":
        return "int", unsigned, True
    if b.startswith("bit"):
        return "long", True, True
    if b.startswith("decimal"):
        return "decimal" + b[7:], False, True
    if b.startswith(("double", "float")):
        return "double" if b.startswith("double") else "float", False, True
    if b.startswith("year"):
        return "short", False, True
    if "blob" in b:
        return "binary", False, True
    return "string", False, True


class _MySQL(_Reader):
    def begin(self) -> None:
        for s in ("set time_zone='+00:00'", "set transaction isolation level repeatable read", "start transaction with consistent snapshot, read only"):
            self.db.execute(s)
        where = "schema=database()"
        for what, table, s in (("view", "views", "table_"), ("trigger", "triggers", "trigger_"), ("function or procedure", "routines", "routine_"), ("event", "events", "event_")):
            self.no[what] += self.q(f"select count(*) from information_schema.{table} where {s}{where}")[0][0]
        self.no["CHECK"] += self.q("select count(*) from information_schema.table_constraints where table_schema=database() and constraint_type='CHECK'")[0][0]

    def names(self) -> list[str]:
        rows = self.q("select table_name, table_comment, create_options from information_schema.tables where table_schema=database() and table_type='BASE TABLE' order by 1")
        self.about = {r[0]: r[1] for r in rows}
        self.no["partitioning of a table"] += sum("partitioned" in (r[2] or "") for r in rows)
        self.cols: dict[str, list] = {}
        for r in self.q("select table_name, column_name, column_type, is_nullable, column_default, extra, column_comment from information_schema.columns where table_schema=database() order by table_name, ordinal_position"):
            self.cols.setdefault(r[0], []).append(r[1:])
        self.idx: dict[str, dict[str, list]] = {}
        expr = "expression" if self.db.dialect == "mysql" else "null"
        for t, i, *r in self.q(f"select table_name, index_name, non_unique, column_name, sub_part is null and index_type='BTREE' and {expr} is null and collation='A' from information_schema.statistics where table_schema=database() order by table_name, index_name, seq_in_index"):
            self.idx.setdefault(t, {}).setdefault(i, []).append(r)
        self.fks: dict[str, dict[str, list]] = {}
        for t, n, *r in self.q("""select k.table_name, k.constraint_name, k.column_name, k.referenced_table_schema=database(), k.referenced_table_name, k.referenced_column_name, r.delete_rule, r.update_rule
                from information_schema.key_column_usage k join information_schema.referential_constraints r on r.constraint_schema=k.table_schema and r.constraint_name=k.constraint_name and r.table_name=k.table_name
                where k.table_schema=database() and k.referenced_table_name is not null order by 1, 2, k.ordinal_position"""):
            self.fks.setdefault(t, {}).setdefault(n, []).append(r)
        # a table made with lower case names is written so in the keys
        self.real = {n.lower(): n for n in self.about}
        return list(self.about)

    def column_names(self, table: str) -> list[str]:
        return [c[0] for c in self.cols[table]]

    def table(self, table: str) -> NewTable:
        ix = dict(self.idx.get(table, {}))
        pk = [x[1] for x in ix.pop("PRIMARY", [])]
        maria, columns = self.db.dialect == "mariadb", []
        for col, t, nullable, default, extra, about in self.cols[table]:
            typ, unsigned, keep = my_type(t)
            labels = [x.replace("''", "'") for x in re.findall(r"'((?:[^']|'')*)'", t)] if t.startswith("enum(") else None
            c: dict[str, Any] = {"column": col, "native": t, "type": typ, "unsigned": unsigned, "required": nullable == "NO" and col not in pk, "enum": self.enum(labels),
                                 "description": self.one_line(about), "identity": "auto_increment" in extra}
            if keep:
                c["sql-type"] = f"{self.db.dialect} {t}"
            q, base = name(col, "mysql"), typ.partition("(")[0]
            c["fallback"] = {"type": "string"}
            if t.startswith("bit"):
                c["expr"] = f"cast({q}+0 as char)"
            elif re.match(r"(multi)?(geometry|point|linestring|polygon)|geomcollection", t):
                c["expr"] = f"st_astext({q})"
                del c["sql-type"]
                self.no["type of a geometry, kept as its text"] += 1
            elif base == "boolean":
                c["expr"] = f"case {q} when 0 then 'false' when 1 then 'true' else cast({q} as char) end"
                c["fallback"] = {"type": "byte", "enum": None}
            elif base == "binary":
                c["expr"] = rf"replace(to_base64({q}),'\n','')"
            elif base == "float":
                c["expr"] = f"cast(cast({q} as double) as char)"
            elif base == "datetimetz":
                c["expr"] = f"concat(replace(cast({q} as char),' ','T'),'Z')"
            elif base == "datetime":
                c["expr"] = f"replace(cast({q} as char),' ','T')"
            if "GENERATED" in extra and "DEFAULT_GENERATED" not in extra:
                self.no["expression of a generated column"] += 1
            elif default is not None:
                self.default(c, default, extra, base, maria)
            if "on update" in extra.lower():
                self.no["ON UPDATE current_timestamp"] += 1
            columns.append(c)
        lines = []
        for _, r in sorted(self.fks.get(table, {}).items(), key=lambda x: [[str(z) for z in y[:4]] for y in x[1]]):
            target = self.real.get(r[0][2].lower(), "") if r[0][1] else ""
            lines += self.foreign_key(table, [x[0] for x in r], target, [x[3] for x in r], r[0][4].lower().replace(" ", "-"), r[0][5] not in ("NO ACTION", "RESTRICT"))
        for not_unique, cs, plain in sorted((bool(x[0][0]), [y[1] or "" for y in x], all(y[2] for y in x)) for x in ix.values()):
            if plain:
                lines.append(f"{'index' if not_unique else 'unique'} columns=" + self.keys(table, cs))
            else:
                self.no["index of another kind"] += 1

        def rows() -> Iterator[tuple]:
            what = ", ".join(c.get("expr") or f"cast({name(c['column'], 'mysql')} as char)" for c in columns)
            order = f" order by {', '.join(name(c, 'mysql') for c in pk)}" if pk else ""
            return self.db.stream(f"select {what} from {name(table, 'mysql')}{order}")
        return self.new(table, columns, {"primary-key": self.keys(table, pk) or None, "description": self.one_line(self.about[table])}, lines, rows)

    def default(self, c: dict, d: str, extra: str, base: str, maria: bool) -> None:
        if d.lower().startswith("current_timestamp"):
            c["default-by"] = "now"
            return
        if maria:   # it shows defaults as SQL
            if d == "NULL":
                return
            m = re.fullmatch(r"'((?:[^']|'')*)'", d, re.S)
            if m:
                d = re.sub(r"\\(.)", r"\1", m[1].replace("''", "'"))
            elif not re.fullmatch(r"-?[0-9.]+|b'[01]*'", d):
                extra = "DEFAULT_GENERATED"
        if "DEFAULT_GENERATED" in extra:
            by = {"curdate()": "today", "uuid()": "uuid"}.get(d.lower())
            if by:
                c["default-by"] = by
            else:
                self.no[f"default {d[:60]}"] += 1
            return
        if base == "boolean":
            d = {"0": "false", "1": "true"}.get(d, d)
        elif d.startswith("b'"):
            d = str(int(d[2:-1] or "0", 2))
        elif base == "binary":
            d = base64.b64encode(bytes.fromhex(d[2:]) if d.startswith("0x") else d.encode()).decode()
        elif base in ("datetime", "datetimetz"):
            d = d.replace(" ", "T") + ("Z" if base == "datetimetz" else "")
        c["default"] = d


# ---- SQLite

def lite_type(t: str) -> tuple[str, bool]:
    """-> type, and whether the declared type has to be kept too. SQLite takes any name: these are the usual ones."""
    b = " ".join(t.lower().split())
    m = re.fullmatch(r"([a-z ]+?) ?(?:\((\d+) ?(?:, ?(\d+) ?)?\))?", b)
    n, p, s = (m[1], m[2], m[3]) if m else (b, None, None)
    known = {"integer": "long", "int": "long", "bigint": "long", "text": "string", "clob": "string", "blob": "binary", "real": "double", "double": "double", "double precision": "double",
             "float": "double", "boolean": "boolean", "bool": "boolean", "date": "date", "datetime": "datetime", "timestamp": "datetime", "json": "json", "uuid": "uuid", "time": "time"}
    kept = n not in ("integer", "text", "blob", "real", "boolean")
    if n in ("numeric", "decimal"):
        return ("decimal" if p is None else f"decimal({p},{s or 0})"), n == "decimal"
    if n in ("varchar", "char", "character varying", "nvarchar", "nchar", "character"):
        return "string" if p is None else f"string({p})", n != "varchar" or p is None
    if n in known:
        return known[n], kept or p is not None
    return ("long" if "int" in n else "string"), bool(b)


def lite_text(v: Any, typ: str) -> Optional[str]:
    if v is None or isinstance(v, str) and not typ.startswith("datetime"):
        return v
    if isinstance(v, str):
        return v[:10] + "T" + v[11:] if v[10:11] == " " else v
    if isinstance(v, bytes):
        return base64.b64encode(v).decode()
    if isinstance(v, float):
        if v in (float("inf"), float("-inf")):
            return "Infinity" if v > 0 else "-Infinity"
        return format(Decimal(repr(v)), "f") if typ.startswith("decimal") else repr(v)
    return {0: "false", 1: "true"}.get(v, str(v)) if typ == "boolean" else str(v)


class _SQLite(_Reader):
    def begin(self) -> None:
        self.db.execute("begin")

    def names(self) -> list[str]:
        self.sql, out = {}, []
        for kind, n, sql in self.q("select type, name, sql from sqlite_master where name not like 'sqlite\\_%' escape '\\' order by name"):
            if kind in ("view", "trigger"):
                self.no[kind] += 1
            elif kind == "table":
                self.sql[n] = sql
                out.append(n)
        virtual = [n for n in out if re.match(r"create\s+virtual", self.sql[n], re.I)]
        shadows = {n for n, k in self.q("select name, type from pragma_table_list where schema='main'") if k == "shadow"}
        self.no["virtual table"] += len(virtual)
        return [n for n in out if n not in virtual and n not in shadows]

    def pragma(self, what: str, of: str) -> list[tuple]:
        return self.q(f"select * from pragma_{what}({literal(of, 'sqlite')})")

    def column_names(self, table: str) -> list[str]:
        return [r[1] for r in self.pragma("table_xinfo", table) if r[6] != 1]

    def primary_key(self, table: str) -> list[str]:
        return [r[1] for r in sorted(self.pragma("table_xinfo", table), key=lambda r: r[5]) if r[5]]

    def table(self, table: str) -> NewTable:
        pk, columns, body = self.primary_key(table), [], re.sub(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|--[^\n]*|/\*.*?\*/", "''", self.sql[table], flags=re.S)
        for word in ("check", "collate"):
            self.no[word.upper()] += len(re.findall(rf"\b{word}\b", body, re.I))
        for end in ("without rowid", "strict"):
            self.no[end.upper()] += bool(re.search(rf"\b{end}\b[^)]*$", body, re.I))
        for _, col, t, needed, default, k, hidden in self.pragma("table_xinfo", table):
            if hidden == 1:
                continue
            typ, keep = lite_type(t)
            c: dict[str, Any] = {"column": col, "native": t, "type": typ, "required": bool(needed) and col not in pk, "fallback": {"type": "string"}}
            c["identity"] = pk == [col] and t.lower() == "integer"
            if keep:
                c["sql-type"] = f"sqlite {t}"
            if hidden:
                self.no["expression of a generated column"] += 1
            elif default is not None:
                self.default(c, default)
            columns.append(c)
        lines, fks = [], {}
        for i, _, target, col, to, up, dl, _m in self.pragma("foreign_key_list", table):
            fks.setdefault(i, []).append((col, target, to, dl, up))
        real = {n.lower(): n for n in self.sql}
        for _, r in sorted(fks.items(), key=lambda x: [y[0] for y in x[1]]):
            target = real.get(r[0][1].lower(), "")
            to = [x[2] for x in r]
            if target in self.table_name:   # names of columns have no case
                case = {c.lower(): c for c in self.column_name[target]}
                to = self.primary_key(target) if None in to else [case.get(x.lower(), x) for x in to]
            mine = {c.lower(): c for c in self.column_name[table]}
            lines += self.foreign_key(table, [mine[x[0].lower()] for x in r], target, to, r[0][3].lower().replace(" ", "-"), r[0][4] != "NO ACTION")
        found = []
        for _, n, unique, origin, partial in self.pragma("index_list", table):
            if origin == "pk":
                continue
            parts = [r for r in self.pragma("index_xinfo", n) if r[5]]
            if partial or any(r[1] < 0 or r[3] or r[4] != "BINARY" for r in parts):
                self.no["unique index on a part of the records or an expression" if unique else "index of another kind"] += 1
            else:
                found.append((not unique, self.keys(table, (r[2] for r in parts))))
        lines += [f"{'index' if i else 'unique'} columns={cs}" for i, cs in sorted(found)]

        def rows() -> Iterator[tuple]:
            what, order = ", ".join(name(c["column"], "sqlite") for c in columns), f" order by {', '.join(name(c, 'sqlite') for c in pk)}" if pk else ""
            types = [c["type"] for c in columns]
            for r in self.db.stream(f"select {what} from {name(table, 'sqlite')}{order}"):
                for i, v in enumerate(r):
                    if isinstance(v, bytes) != (types[i] == "binary") and v is not None:
                        self.binary(table, columns, i)   # changes the type
                        types = [c["type"] for c in columns]
                yield tuple(map(lite_text, r, types))
        return self.new(table, columns, {"primary-key": self.keys(table, pk) or None}, lines, rows)

    def binary(self, table: str, columns: list[dict], i: int) -> None:
        """A column with bytes and no binary type, or the other way round: all its values are of one kind, or it cannot be written."""
        c = columns[i]
        q = name(c["column"], "sqlite")
        kinds = {k == "blob" for k, in self.q(f"select distinct typeof({q}) from {name(table, 'sqlite')} where {q} is not null")}
        if len(kinds) > 1:
            raise DumpError(f"{table}.{c['column']} has both binary values and texts or numbers")
        c["type"] = "binary" if True in kinds else "string"
        if c["native"]:
            c["sql-type"] = f"sqlite {c['native']}"
        c.pop("enum", None)

    def default(self, c: dict, d: str) -> None:
        m = re.fullmatch(r"\(*('(?:[^']|'')*'|\"[^\"]*\"|[+-]?[0-9.]+(?:e[+-]?\d+)?|x'[0-9a-f]*'|true|false|null|current_timestamp|current_date)\)*", d.strip(), re.I)
        if not m:
            self.no[f"default {d[:60]}"] += 1
            return
        v = m[1]
        if v.lower() == "null":
            return
        if v.lower() in ("current_timestamp", "current_date"):
            c["default-by"] = "now" if v.lower() == "current_timestamp" else "today"
            return
        if v[0] in "'\"":
            v = v[1:-1].replace(v[0] * 2, v[0])
        elif v[0] in "xX":
            v = base64.b64encode(bytes.fromhex(v[2:-1])).decode()
        elif c["type"] == "boolean":
            v = {"0": "false", "1": "true"}.get(v, v.lower())
        elif v.lower() in ("true", "false"):
            v = {"true": "1", "false": "0"}[v.lower()]
        c["default"] = lite_text(v, c["type"])
