"""Shared SQL Server operations for MCP tools and REST API."""

from __future__ import annotations

from typing import Any

from sqlserver_mcp.config import Settings
from sqlserver_mcp.database import format_result
from sqlserver_mcp.registry import DatabaseNotAllowedError, DatabaseRegistry
from sqlserver_mcp.security import QueryValidationError


def _error(message: str) -> dict[str, Any]:
    return {"ok": False, "error": message}


def _success(**payload: Any) -> dict[str, Any]:
    return {"ok": True, **payload}


def query_result_payload(result) -> dict[str, Any]:
    return {
        "columns": result.columns,
        "rows": [list(row) for row in result.rows],
        "row_count": result.row_count,
        "truncated": result.truncated,
        "mode": result.mode.value,
        "markdown": format_result(result),
    }


class SqlServerOperations:
    """Database operations used by MCP tools and the HTTP API."""

    def __init__(self, registry: DatabaseRegistry, settings: Settings) -> None:
        self._registry = registry
        self._settings = settings

    async def list_databases(self) -> dict[str, Any]:
        on_server = self._registry.list_server_databases()
        configured = [
            {
                "name": db.name,
                "description": db.description,
                "default": db.is_default,
                "allow_write": (
                    db.allow_write
                    if db.allow_write is not None
                    else self._settings.mssql_allow_write
                ),
                "tags": list(db.tags),
            }
            for db in self._registry.configured_databases()
        ]
        return _success(
            server=f"{self._settings.mssql_server}:{self._settings.mssql_port}",
            default_database=self._registry.default_database,
            configured_databases=configured,
            on_server=[
                {
                    "name": row.name,
                    "state": row.state,
                    "recovery_model": row.recovery_model,
                    "compatibility_level": row.compatibility_level,
                    "mcp_configured": row.is_configured,
                }
                for row in on_server
            ],
        )

    async def list_schemas(self, database: str | None = None) -> dict[str, Any]:
        try:
            svc = self._registry.get_service(database)
            schemas = await svc.list_schemas()
            return _success(database=svc.database_name, schemas=schemas)
        except (DatabaseNotAllowedError, RuntimeError) as exc:
            return _error(str(exc))

    async def list_tables(
        self,
        database: str | None = None,
        schema: str | None = None,
    ) -> dict[str, Any]:
        try:
            svc = self._registry.get_service(database)
            tables = await svc.list_tables(schema)
            return _success(
                database=svc.database_name,
                tables=tables,
                count=len(tables),
            )
        except (DatabaseNotAllowedError, RuntimeError) as exc:
            return _error(str(exc))

    async def describe_table(
        self,
        table: str,
        schema: str = "dbo",
        database: str | None = None,
    ) -> dict[str, Any]:
        try:
            svc = self._registry.get_service(database)
            columns = await svc.describe_table(schema, table)
            if not columns:
                return _error(f"Not found: {svc.database_name}.{schema}.{table}")
            return _success(
                database=svc.database_name,
                schema=schema,
                table=table,
                columns=columns,
            )
        except (DatabaseNotAllowedError, RuntimeError) as exc:
            return _error(str(exc))

    async def table_column_counts(
        self,
        table: str,
        schema: str = "dbo",
        database: str | None = None,
        max_columns: int = 50,
    ) -> dict[str, Any]:
        try:
            svc = self._registry.get_service(database)
            counts = await svc.table_column_counts(schema, table, max_columns)
            return _success(
                database=svc.database_name,
                schema=schema,
                table=table,
                column_counts=counts,
            )
        except (DatabaseNotAllowedError, RuntimeError) as exc:
            return _error(str(exc))

    async def search_objects(
        self,
        name_pattern: str,
        database: str | None = None,
        object_types: str | None = None,
    ) -> dict[str, Any]:
        try:
            svc = self._registry.get_service(database)
            objects = await svc.search_objects(name_pattern, object_types)
            return _success(
                database=svc.database_name,
                pattern=name_pattern,
                objects=objects,
                count=len(objects),
            )
        except (DatabaseNotAllowedError, RuntimeError) as exc:
            return _error(str(exc))

    async def execute_query(
        self,
        sql: str,
        database: str | None = None,
        parameters: list[Any] | None = None,
    ) -> dict[str, Any]:
        try:
            svc = self._registry.get_service(database)
            result = await svc.execute_query(sql, parameters=parameters)
            return _success(
                database=svc.database_name,
                result=query_result_payload(result),
            )
        except QueryValidationError as exc:
            return _error(f"Query rejected: {exc}")
        except (DatabaseNotAllowedError, RuntimeError) as exc:
            return _error(str(exc))

    async def get_database_info(self, database: str | None = None) -> dict[str, Any]:
        try:
            svc = self._registry.get_service(database)
            info_sql = """
                SELECT
                    DB_NAME() AS database_name,
                    @@SERVERNAME AS server_name,
                    SUSER_SNAME() AS login_name,
                    CAST(SERVERPROPERTY('ProductVersion') AS varchar(50)) AS product_version,
                    CAST(SERVERPROPERTY('Edition') AS varchar(100)) AS edition,
                    GETUTCDATE() AS server_utc_time
            """
            info_result = await svc.execute_query(info_sql)
            size_sql = """
                SELECT
                    CAST(SUM(CASE WHEN type = 0 THEN size END) * 8.0 / 1024 AS decimal(18,2)) AS data_mb,
                    CAST(SUM(CASE WHEN type = 1 THEN size END) * 8.0 / 1024 AS decimal(18,2)) AS log_mb
                FROM sys.database_files
            """
            size_result = await svc.execute_query(size_sql)
            return _success(
                database=svc.database_name,
                server_info=query_result_payload(info_result),
                size=query_result_payload(size_result),
                configuration={
                    "server": f"{self._settings.mssql_server}:{self._settings.mssql_port}",
                    "database": svc.database_name,
                    "configured_databases": [
                        db.name for db in self._settings.database_catalog()
                    ],
                    "default_database": self._registry.default_database,
                    "allow_write": svc._allow_write,  # noqa: SLF001
                    "max_rows": self._settings.mssql_max_rows,
                    "query_timeout_seconds": self._settings.mssql_query_timeout,
                },
            )
        except (DatabaseNotAllowedError, RuntimeError) as exc:
            return _error(str(exc))

    async def invoke_tool(self, tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Dispatch by tool name (same names as MCP tools)."""
        args = arguments or {}
        handlers = {
            "list_databases": lambda: self.list_databases(),
            "list_schemas": lambda: self.list_schemas(args.get("database")),
            "list_tables": lambda: self.list_tables(
                args.get("database"), args.get("schema")
            ),
            "describe_table": lambda: self.describe_table(
                table=args["table"],
                schema=args.get("schema", "dbo"),
                database=args.get("database"),
            ),
            "table_column_counts": lambda: self.table_column_counts(
                table=args["table"],
                schema=args.get("schema", "dbo"),
                database=args.get("database"),
                max_columns=args.get("max_columns", 50),
            ),
            "search_objects": lambda: self.search_objects(
                name_pattern=args["name_pattern"],
                database=args.get("database"),
                object_types=args.get("object_types"),
            ),
            "execute_query": lambda: self.execute_query(
                sql=args["sql"],
                database=args.get("database"),
            ),
            "execute_parameterized_query": lambda: self.execute_query(
                sql=args["sql"],
                database=args.get("database"),
                parameters=args.get("parameters"),
            ),
            "get_database_info": lambda: self.get_database_info(args.get("database")),
        }
        if tool not in handlers:
            return _error(
                f"Unknown tool '{tool}'. Supported: {', '.join(sorted(handlers))}"
            )
        try:
            return await handlers[tool]()
        except KeyError as exc:
            return _error(f"Missing required argument: {exc.args[0]}")

    async def run_text(
        self,
        text: str,
        database: str | None = None,
        *,
        mode: str = "auto",
    ) -> dict[str, Any]:
        """
        Run from plain text input.

        - mode=sql or auto-detected SQL: runs execute_query
        - mode=tool: requires tool + arguments in text as JSON (not supported here; use invoke)
        """
        stripped = text.strip()
        if not stripped:
            return _error("Text cannot be empty.")

        normalized = mode.strip().lower()
        if normalized in ("sql", "query"):
            return await self.execute_query(stripped, database=database)

        if normalized == "auto":
            first = stripped.split(None, 1)[0].upper().rstrip("(")
            if first in ("SELECT", "WITH", "SHOW", "DESCRIBE", "EXPLAIN"):
                return await self.execute_query(stripped, database=database)
            return _error(
                "Text does not look like SQL. Send a SELECT/WITH query, or use "
                "POST /api/v1/invoke with tool and arguments."
            )

        return _error(f"Unknown mode '{mode}'. Use auto, sql, or invoke via /api/v1/invoke.")
