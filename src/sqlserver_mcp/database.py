"""SQL Server access layer with connection pooling."""

from __future__ import annotations

import asyncio
import logging
import queue
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator

import pyodbc

from sqlserver_mcp.config import Settings
from sqlserver_mcp.security import QueryMode, QueryValidationError, enforce_row_limit, validate_query

logger = logging.getLogger(__name__)


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[tuple[Any, ...]]
    row_count: int
    truncated: bool
    mode: QueryMode


class ConnectionPool:
    """Thread-safe ODBC connection pool."""

    def __init__(self, settings: Settings, *, database: str) -> None:
        self._settings = settings
        self._database = database
        self._conn_str = settings.connection_string(database)
        self._pool: queue.Queue[pyodbc.Connection] = queue.Queue(maxsize=settings.mssql_pool_size)
        self._lock = threading.Lock()
        self._closed = False

    @property
    def database(self) -> str:
        return self._database

    def _create_connection(self) -> pyodbc.Connection:
        conn = pyodbc.connect(self._conn_str, autocommit=False)
        conn.timeout = self._settings.mssql_query_timeout
        return conn

    def initialize(self) -> None:
        """Warm the pool and verify connectivity."""
        for _ in range(self._settings.mssql_pool_size):
            self._pool.put(self._create_connection())
        with self._borrow() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT DB_NAME() AS current_db, @@VERSION AS version")
            row = cursor.fetchone()
            logger.info(
                "Connected to SQL Server database=%s",
                row[0] if row else "unknown",
            )

    @contextmanager
    def _borrow(self) -> Iterator[pyodbc.Connection]:
        if self._closed:
            raise RuntimeError("Connection pool is closed.")
        conn = self._pool.get()
        try:
            yield conn
        except pyodbc.Error:
            try:
                conn.close()
            except pyodbc.Error:
                pass
            conn = self._create_connection()
            raise
        finally:
            if not self._closed:
                try:
                    if conn.closed:
                        conn = self._create_connection()
                    self._pool.put(conn)
                except queue.Full:
                    conn.close()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            while not self._pool.empty():
                try:
                    conn = self._pool.get_nowait()
                    conn.close()
                except (queue.Empty, pyodbc.Error):
                    pass

    def execute(
        self,
        sql: str,
        *,
        allow_write: bool,
        max_rows: int,
        parameters: list[Any] | None = None,
    ) -> QueryResult:
        mode = validate_query(sql, allow_write=allow_write)
        executable = sql.strip().rstrip(";")
        if mode == QueryMode.READ:
            executable = enforce_row_limit(executable, max_rows)

        with self._borrow() as conn:
            cursor = conn.cursor()
            try:
                if parameters:
                    cursor.execute(executable, parameters)
                else:
                    cursor.execute(executable)

                if cursor.description:
                    columns = [col[0] for col in cursor.description]
                    fetched = cursor.fetchmany(max_rows + 1)
                    truncated = len(fetched) > max_rows
                    rows = fetched[:max_rows]
                    if mode == QueryMode.WRITE:
                        conn.commit()
                    return QueryResult(
                        columns=columns,
                        rows=[tuple(row) for row in rows],
                        row_count=len(rows),
                        truncated=truncated,
                        mode=mode,
                    )

                conn.commit()
                return QueryResult(
                    columns=["rows_affected"],
                    rows=[(cursor.rowcount,)],
                    row_count=1,
                    truncated=False,
                    mode=mode,
                )
            except pyodbc.Error:
                conn.rollback()
                raise

    def fetch_schema_tables(self, schema: str | None = None) -> list[dict[str, Any]]:
        sql = """
            SELECT TABLE_SCHEMA, TABLE_NAME, TABLE_TYPE
            FROM INFORMATION_SCHEMA.TABLES
            WHERE (? IS NULL OR TABLE_SCHEMA = ?)
            ORDER BY TABLE_SCHEMA, TABLE_NAME
        """
        schema_val = schema
        with self._borrow() as conn:
            cursor = conn.cursor()
            cursor.execute(sql, (schema_val, schema_val))
            return [
                {
                    "schema": row[0],
                    "name": row[1],
                    "type": row[2],
                }
                for row in cursor.fetchall()
            ]

    def fetch_table_columns(self, schema: str, table: str) -> list[dict[str, Any]]:
        sql = """
            SELECT
                c.COLUMN_NAME,
                c.DATA_TYPE,
                c.CHARACTER_MAXIMUM_LENGTH,
                c.NUMERIC_PRECISION,
                c.NUMERIC_SCALE,
                c.IS_NULLABLE,
                c.COLUMN_DEFAULT,
                CASE WHEN pk.COLUMN_NAME IS NOT NULL THEN 1 ELSE 0 END AS IS_PRIMARY_KEY
            FROM INFORMATION_SCHEMA.COLUMNS c
            LEFT JOIN (
                SELECT ku.TABLE_SCHEMA, ku.TABLE_NAME, ku.COLUMN_NAME
                FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS tc
                JOIN INFORMATION_SCHEMA.KEY_COLUMN_USAGE ku
                    ON tc.CONSTRAINT_NAME = ku.CONSTRAINT_NAME
                    AND tc.TABLE_SCHEMA = ku.TABLE_SCHEMA
                WHERE tc.CONSTRAINT_TYPE = 'PRIMARY KEY'
            ) pk ON c.TABLE_SCHEMA = pk.TABLE_SCHEMA
                AND c.TABLE_NAME = pk.TABLE_NAME
                AND c.COLUMN_NAME = pk.COLUMN_NAME
            WHERE c.TABLE_SCHEMA = ? AND c.TABLE_NAME = ?
            ORDER BY c.ORDINAL_POSITION
        """
        with self._borrow() as conn:
            cursor = conn.cursor()
            cursor.execute(sql, (schema, table))
            return [
                {
                    "name": row[0],
                    "data_type": row[1],
                    "max_length": row[2],
                    "precision": row[3],
                    "scale": row[4],
                    "nullable": row[5] == "YES",
                    "default": row[6],
                    "primary_key": bool(row[7]),
                }
                for row in cursor.fetchall()
            ]

    def fetch_schemas(self) -> list[str]:
        sql = """
            SELECT SCHEMA_NAME
            FROM INFORMATION_SCHEMA.SCHEMATA
            ORDER BY SCHEMA_NAME
        """
        with self._borrow() as conn:
            cursor = conn.cursor()
            cursor.execute(sql)
            return [row[0] for row in cursor.fetchall()]

    def fetch_column_metadata(self, schema: str, table: str) -> list[dict[str, Any]]:
        sql = """
            SELECT COLUMN_NAME, ORDINAL_POSITION, DATA_TYPE, IS_NULLABLE
            FROM INFORMATION_SCHEMA.COLUMNS
            WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ?
            ORDER BY ORDINAL_POSITION
        """
        with self._borrow() as conn:
            cursor = conn.cursor()
            cursor.execute(sql, (schema, table))
            return [
                {
                    "name": row[0],
                    "position": row[1],
                    "data_type": row[2],
                    "nullable": row[3] == "YES",
                }
                for row in cursor.fetchall()
            ]

    def fetch_column_non_null_counts(
        self, schema: str, table: str, max_columns: int = 50
    ) -> list[dict[str, Any]]:
        """Non-null counts per column (capped for wide tables)."""
        columns = self.fetch_column_metadata(schema, table)[:max_columns]
        if not columns:
            return []
        with self._borrow() as conn:
            cursor = conn.cursor()
            cursor.execute(
                f"SELECT COUNT(*) FROM [{schema}].[{table}]"  # noqa: S608 — schema/table validated
            )
            total = cursor.fetchone()[0]
            results = []
            for col in columns:
                name = col["name"]
                cursor.execute(
                    f"SELECT COUNT([{name}]) FROM [{schema}].[{table}]"  # noqa: S608
                )
                non_null = cursor.fetchone()[0]
                results.append(
                    {
                        "column": name,
                        "data_type": col["data_type"],
                        "non_null_count": non_null,
                        "null_count": total - non_null,
                        "fill_percent": round(100.0 * non_null / total, 1) if total else 0,
                    }
                )
            if len(self.fetch_column_metadata(schema, table)) > max_columns:
                results.append(
                    {
                        "column": "(truncated)",
                        "note": f"Only first {max_columns} columns analyzed",
                    }
                )
            return results

    def search_objects(
        self, name_pattern: str, object_types: str | None = None
    ) -> list[dict[str, Any]]:
        pattern = name_pattern if "%" in name_pattern else f"%{name_pattern}%"
        sql = """
            SELECT
                SCHEMA_NAME(o.schema_id) AS schema_name,
                o.name AS object_name,
                o.type_desc AS object_type
            FROM sys.objects o
            WHERE o.name LIKE ?
              AND o.type IN ('U', 'V', 'P', 'FN', 'IF', 'TF')
        """
        params: list[Any] = [pattern]
        if object_types:
            sql += " AND o.type_desc LIKE ?"
            params.append(f"%{object_types}%")
        sql += " ORDER BY o.type_desc, schema_name, object_name"
        with self._borrow() as conn:
            cursor = conn.cursor()
            cursor.execute(sql, params)
            return [
                {
                    "schema": row[0],
                    "name": row[1],
                    "type": row[2],
                }
                for row in cursor.fetchall()
            ]


class DatabaseService:
    """Async facade over the sync ODBC pool."""

    def __init__(
        self,
        pool: ConnectionPool,
        settings: Settings,
        *,
        database_name: str,
        allow_write: bool,
    ) -> None:
        self._pool = pool
        self._settings = settings
        self._database_name = database_name
        self._allow_write = allow_write

    async def run_in_executor(self, func, *args, **kwargs):
        return await asyncio.to_thread(func, *args, **kwargs)

    async def execute_query(
        self,
        sql: str,
        parameters: list[Any] | None = None,
    ) -> QueryResult:
        try:
            return await self.run_in_executor(
                self._pool.execute,
                sql,
                allow_write=self._allow_write,
                max_rows=self._settings.mssql_max_rows,
                parameters=parameters,
            )
        except QueryValidationError:
            raise
        except pyodbc.Error as exc:
            raise RuntimeError(f"SQL Server error: {exc}") from exc

    async def list_schemas(self) -> list[str]:
        return await self.run_in_executor(self._pool.fetch_schemas)

    async def list_tables(self, schema: str | None = None) -> list[dict[str, Any]]:
        return await self.run_in_executor(self._pool.fetch_schema_tables, schema)

    async def describe_table(self, schema: str, table: str) -> list[dict[str, Any]]:
        return await self.run_in_executor(self._pool.fetch_table_columns, schema, table)

    async def table_column_counts(
        self, schema: str, table: str, max_columns: int = 50
    ) -> list[dict[str, Any]]:
        return await self.run_in_executor(
            self._pool.fetch_column_non_null_counts, schema, table, max_columns
        )

    async def search_objects(
        self, name_pattern: str, object_types: str | None = None
    ) -> list[dict[str, Any]]:
        return await self.run_in_executor(
            self._pool.search_objects, name_pattern, object_types
        )

    @property
    def database_name(self) -> str:
        return self._database_name


def format_result(result: QueryResult) -> str:
    """Format query results as markdown table for LLM consumption."""
    if not result.columns:
        return "_No columns returned._"

    lines = [
        f"**Mode:** {result.mode.value} | **Rows:** {result.row_count}"
        + (" (truncated)" if result.truncated else ""),
        "",
    ]
    header = "| " + " | ".join(result.columns) + " |"
    sep = "| " + " | ".join("---" for _ in result.columns) + " |"
    lines.extend([header, sep])
    for row in result.rows:
        cells = ["" if v is None else str(v) for v in row]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)
