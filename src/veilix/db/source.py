import sqlite3
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from datetime import date, datetime, time
from decimal import Decimal
from math import isfinite
from pathlib import Path
from time import monotonic

from sqlalchemy import Connection, create_engine, inspect, types
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from veilix.config import SourceConfig
from veilix.db.models import Column, ForeignKey, Schema, Table
from veilix.domain import Error, canonical

type Scalar = bool | int | float | str | None


def normalized(value: object) -> Scalar:
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, float) and isfinite(value):
        return value
    if isinstance(value, Decimal) and value.is_finite():
        return format(value, "f")
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    raise Error("unsupported_result_type")


def family(declared: types.TypeEngine) -> str:
    for sql_type, name in (
        (types.Boolean, "boolean"),
        (types.Integer, "integer"),
        (types.Float, "float"),
        (types.Numeric, "decimal"),
        (types.DateTime, "datetime"),
        (types.Date, "date"),
        (types.String, "text"),
    ):
        if isinstance(declared, sql_type):
            return name
    return "unsupported"


class ReadSource:
    def __init__(self, config: SourceConfig, timeout_ms: int = 2000) -> None:
        self.config = config
        self.timeout_ms = timeout_ms
        if config.dialect == "sqlite":
            if config.namespace != "main":
                raise ValueError("SQLite sources must use the main schema")
            uri = Path(config.location.get_secret_value()).resolve().as_uri() + "?mode=ro"

            def open_readonly() -> sqlite3.Connection:
                conn = sqlite3.connect(uri, uri=True, timeout=timeout_ms / 1000)
                conn.execute("PRAGMA query_only = ON")
                conn.execute("PRAGMA trusted_schema = OFF")
                conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 2_097_152)
                return conn

            self.engine = create_engine("sqlite://", creator=open_readonly, poolclass=NullPool)
        else:
            location = config.location.get_secret_value()
            if not location.startswith("postgresql+psycopg://"):
                raise ValueError("PostgreSQL requires a Psycopg 3 SQLAlchemy URL")
            if (
                config.namespace.lower().startswith("pg_")
                or config.namespace == "information_schema"
            ):
                raise ValueError("system schemas are unavailable")
            self.engine = create_engine(
                location,
                connect_args={"connect_timeout": 3},
                poolclass=NullPool,
                hide_parameters=True,
            )

    @contextmanager
    def snapshot(self) -> Generator["SourceSnapshot"]:
        try:
            with self.engine.connect() as conn:
                if self.config.dialect == "postgres":
                    conn.exec_driver_sql(
                        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
                    )
                    conn.exec_driver_sql("SET LOCAL search_path = pg_catalog")
                    conn.exec_driver_sql(
                        "SELECT set_config('statement_timeout', %s, true)", (str(self.timeout_ms),)
                    ).close()
                    elevated = conn.exec_driver_sql(
                        "SELECT rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR "
                        "rolbypassrls FROM pg_roles WHERE rolname = current_user"
                    ).scalar_one()
                    if elevated:
                        raise Error("source_role_not_restricted", 503)
                else:
                    conn.exec_driver_sql("BEGIN")
                yield SourceSnapshot(self, conn)
        except (SQLAlchemyError, sqlite3.Error, OSError):
            raise Error("source_operation_failed", 503) from None


class SourceSnapshot:
    def __init__(self, source: ReadSource, connection: Connection) -> None:
        self.source = source
        self.connection = connection

    def quote(self, identifier: str) -> str:
        return self.connection.dialect.identifier_preparer.quote_identifier(identifier)

    def table_sql(self, table: str) -> str:
        return f"{self.quote(self.source.config.namespace)}.{self.quote(table)}"

    def schema(self) -> Schema:
        inspector = inspect(self.connection)
        config = self.source.config
        ns = config.namespace
        tables = []
        if config.dialect == "sqlite":
            names = {
                row[1]
                for row in self.connection.exec_driver_sql("PRAGMA main.table_list")
                if row[2] == "table" and not row[1].startswith("sqlite_")
            }
        else:
            names = {
                row[0]
                for row in self.connection.exec_driver_sql(
                    "SELECT c.relname FROM pg_namespace n JOIN pg_class c ON n.oid=c.relnamespace "
                    "WHERE n.nspname=%s AND c.relkind='r' "
                    "AND NOT c.relhassubclass AND NOT c.relispartition "
                    "AND NOT pg_has_role(c.relowner, 'MEMBER') "
                    "AND has_table_privilege(c.oid, 'SELECT') "
                    "AND NOT has_table_privilege(c.oid, 'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER')",
                    (ns,),
                )
            }
        if len(names) > 128:
            raise Error("schema_limit_exceeded", 503)
        for name in sorted(names):
            cols = inspector.get_columns(name, schema=ns)
            if len(cols) > 128:
                raise Error("schema_limit_exceeded", 503)
            pk = inspector.get_pk_constraint(name, schema=ns).get("constrained_columns") or []
            foreign = tuple(
                sorted(
                    (
                        ForeignKey(
                            columns=tuple(fk["constrained_columns"]),
                            table=fk["referred_table"],
                            target_columns=tuple(fk["referred_columns"]),
                        )
                        for fk in inspector.get_foreign_keys(name, schema=ns)
                        if fk["referred_table"] in names and fk["referred_schema"] in (None, ns)
                    ),
                    key=lambda item: (item.columns, item.table, item.target_columns),
                )
            )
            unique = tuple(
                sorted(
                    tuple(entry["column_names"])
                    for entry in inspector.get_unique_constraints(name, schema=ns)
                )
            )
            tables.append(
                Table(
                    name=name,
                    columns=tuple(
                        Column(
                            name=col["name"],
                            declared_type=str(col["type"]),
                            family=family(col["type"]),
                            nullable=bool(col["nullable"]),
                        )
                        for col in cols
                    ),
                    primary_key=tuple(pk),
                    foreign_keys=foreign,
                    unique=unique,
                    checks=len(inspector.get_check_constraints(name, schema=ns)),
                )
            )
        if config.dialect == "sqlite":
            revision = str(
                self.connection.exec_driver_sql("PRAGMA main.schema_version").scalar_one()
            )
        else:
            # OIDs change when a relation or named constraint is dropped and recreated.
            rows = self.connection.exec_driver_sql(
                "SELECT c.relname, c.oid, COALESCE(array_agg(k.oid ORDER BY k.oid), '{}') "
                "FROM pg_namespace n JOIN pg_class c ON n.oid=c.relnamespace "
                "LEFT JOIN pg_constraint k ON k.conrelid=c.oid WHERE n.nspname=%s "
                "GROUP BY c.relname, c.oid ORDER BY c.relname",
                (ns,),
            )
            revision = canonical([list(row) for row in rows if row[0] in names])
        return Schema(source=config.id, namespace=ns, tables=tuple(tables), ddl_epoch=revision)

    def sample(self, table: Table, limit: int = 64) -> dict[str, list[Scalar]]:
        if not 1 <= limit <= 256:
            raise ValueError("sample size out of bounds")
        columns = [
            column for column in table.columns if column.family not in {"unsupported", "float"}
        ]
        if not columns or not table.primary_key:
            return {}
        projections = [
            f"substr({self.quote(col.name)}, 1, 1024)"
            if col.family == "text"
            else self.quote(col.name)
            for col in columns
        ]
        order = ", ".join(map(self.quote, table.primary_key))
        placeholder = "?" if self.source.config.dialect == "sqlite" else "%s"
        sql = (
            f"SELECT {', '.join(projections)} FROM {self.table_sql(table.name)} "
            f"ORDER BY {order} LIMIT {placeholder}"
        )
        result: dict[str, list[Scalar]] = {column.name: [] for column in columns}
        with self._deadline(), self.connection.exec_driver_sql(sql, (limit,)) as cursor:
            for row in cursor:
                for column, value in zip(columns, row, strict=True):
                    result[column.name].append(normalized(value))
        return result

    @contextmanager
    def _deadline(self) -> Generator[None]:
        if self.source.config.dialect != "sqlite":
            yield
            return
        raw = self.connection.connection.driver_connection
        assert isinstance(raw, sqlite3.Connection)
        deadline = monotonic() + self.source.timeout_ms / 1000
        raw.set_progress_handler(lambda: int(monotonic() >= deadline), 1000)
        try:
            yield
        finally:
            raw.set_progress_handler(None, 0)

    @contextmanager
    def restricted_statements(self, tables: set[str]) -> Generator[None]:
        if self.source.config.dialect != "sqlite":
            yield
            return
        raw = self.connection.connection.driver_connection
        assert isinstance(raw, sqlite3.Connection)

        def authorize(action, first, second, database, _origin):
            if action == sqlite3.SQLITE_SELECT:
                return sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_READ and database == "main" and first in tables:
                return sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_FUNCTION and second in {"count", "abs"}:
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        raw.set_authorizer(authorize)
        try:
            yield
        finally:
            raw.set_authorizer(None)

    def execute(
        self, approved_sql: str, parameters: Sequence[Scalar], max_rows: int, max_bytes: int
    ) -> tuple[tuple[str, ...], list[tuple[Scalar, ...]]]:
        """Internal entry point for SQL emitted by the query guard."""
        size = 0
        rows = []
        with (
            self._deadline(),
            self.connection.exec_driver_sql(approved_sql, tuple(parameters)) as cursor,
        ):
            names = tuple(cursor.keys())
            for row in cursor:
                if len(rows) >= max_rows:
                    raise Error("row_limit_exceeded", 422)
                values = tuple(normalized(value) for value in row)
                size += len(canonical(values).encode("utf-8"))
                if size > max_bytes:
                    raise Error("result_limit_exceeded", 422)
                rows.append(values)
        return names, rows


def integrity_digest(source: ReadSource) -> tuple[str, dict[str, int]]:
    """Hash canonical rows in primary key order for a trusted integrity check."""
    import hashlib

    digest = hashlib.sha256()
    counts = {}
    with source.snapshot() as snapshot:
        schema = snapshot.schema()
        for table in schema.tables:
            if not table.primary_key:
                raise Error("integrity_requires_primary_keys")
            fields = ", ".join(snapshot.quote(column.name) for column in table.columns)
            ordering = ", ".join(snapshot.quote(key) for key in table.primary_key)
            sql = f"SELECT {fields} FROM {snapshot.table_sql(table.name)} ORDER BY {ordering}"
            digest.update(
                (canonical([table.name, [col.name for col in table.columns]]) + "\n").encode()
            )
            count = 0
            with (
                snapshot._deadline(),
                snapshot.connection.execution_options(stream_results=True).exec_driver_sql(
                    sql
                ) as cursor,
            ):
                for row in cursor:
                    digest.update((canonical([normalized(value) for value in row]) + "\n").encode())
                    count += 1
            counts[table.name] = count
    return digest.hexdigest(), counts
