"""
SQL Server MCP server — multi-database, production prompts.

Run: python -m sqlserver_mcp
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from mcp.server.fastmcp import Context, FastMCP
from mcp.server.session import ServerSession

from sqlserver_mcp.config import Settings, get_settings
from sqlserver_mcp.prompts import (
    analyze_table,
    compare_databases,
    data_quality_audit,
    explore_database,
    packet_master_analysis,
    performance_audit,
    production_healthcheck,
    safe_adhoc_query,
    stored_procedure_review,
)
from sqlserver_mcp.registry import DatabaseRegistry
from sqlserver_mcp.service import SqlServerOperations

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger("sqlserver_mcp")


@dataclass
class AppContext:
    settings: Settings
    registry: DatabaseRegistry
    ops: SqlServerOperations


def _ops(ctx: Context[ServerSession, AppContext]) -> SqlServerOperations:
    return ctx.request_context.lifespan_context.ops


def _settings(ctx: Context[ServerSession, AppContext]) -> Settings:
    return ctx.request_context.lifespan_context.settings


def _mcp_json(result: dict) -> str:
    if not result.get("ok"):
        return json.dumps({"error": result.get("error", "Unknown error")}, indent=2)
    payload = {k: v for k, v in result.items() if k != "ok"}
    return json.dumps(payload, indent=2, default=str)


def _db_param_help(settings: Settings) -> str:
    names = ", ".join(f'"{db.name}"' for db in settings.database_catalog())
    default = next(
        (db.name for db in settings.database_catalog() if db.is_default),
        settings.database_catalog()[0].name,
    )
    return f"Target database on server {settings.mssql_server}. Configured: {names}. Default: {default}."


@asynccontextmanager
async def app_lifespan(_server: FastMCP) -> AsyncIterator[AppContext]:
    from sqlserver_mcp.config import find_env_file

    settings = get_settings()
    registry = DatabaseRegistry(settings)
    try:
        registry.initialize()
    except Exception as exc:
        env_path = find_env_file()
        pwd_len = len(settings.mssql_password.get_secret_value())
        dbs = [db.name for db in settings.database_catalog()]
        logger.error("Failed to initialize database pools: %s", exc)
        logger.error(
            "Config: .env=%s password_loaded=%s databases=%s",
            env_path or "(not found)",
            pwd_len > 0,
            dbs,
        )
        raise
    ops = SqlServerOperations(registry, settings)
    yield AppContext(settings=settings, registry=registry, ops=ops)
    registry.close()
    logger.info("SQL Server MCP shutdown complete.")


def create_mcp() -> FastMCP:
    settings = get_settings()
    return FastMCP(
        settings.mcp_server_name,
        lifespan=app_lifespan,
        host=settings.mcp_http_host,
        port=settings.mcp_http_port,
        json_response=True,
        instructions=(
            "SQL Server MCP for one instance with multiple databases. "
            "Always pass `database` when the user names a specific DB. "
            "Use MCP prompts for guided workflows (explore, performance, data quality). "
            "Read-only by default; never run writes without explicit user approval."
        ),
    )


mcp = create_mcp()


@mcp.tool()
async def list_databases(ctx: Context[ServerSession, AppContext]) -> str:
    """
    List databases configured for MCP and all user databases on the SQL Server instance.

    Use this first to choose the correct `database` parameter for other tools.
    """
    return _mcp_json(await _ops(ctx).list_databases())


@mcp.tool()
async def list_schemas(
    ctx: Context[ServerSession, AppContext],
    database: str | None = None,
) -> str:
    """
    List schemas in a database.

    Args:
        database: Database name (e.g. SJSINGLE). Uses default if omitted.
    """
    return _mcp_json(await _ops(ctx).list_schemas(database))


@mcp.tool()
async def list_tables(
    ctx: Context[ServerSession, AppContext],
    schema: str | None = None,
    database: str | None = None,
) -> str:
    """
    List tables and views, optionally filtered by schema.

    Args:
        schema: Schema name (e.g. Single, dbo, SJWEB).
        database: Database name on this server.
    """
    return _mcp_json(await _ops(ctx).list_tables(database, schema))


@mcp.tool()
async def describe_table(
    ctx: Context[ServerSession, AppContext],
    table: str,
    schema: str = "dbo",
    database: str | None = None,
) -> str:
    """
    Column definitions, types, nullability, defaults, and primary keys.

    Args:
        table: Table or view name.
        schema: Schema name (default dbo; use Single for SJSINGLE diamond tables).
        database: Database name.
    """
    return _mcp_json(await _ops(ctx).describe_table(table, schema, database))


@mcp.tool()
async def table_column_counts(
    ctx: Context[ServerSession, AppContext],
    table: str,
    schema: str = "dbo",
    database: str | None = None,
    max_columns: int = 50,
) -> str:
    """
    Non-null vs null counts per column (data profiling). Capped at max_columns for wide tables.

    Args:
        table: Table name.
        schema: Schema name.
        database: Database name.
        max_columns: Max columns to profile (default 50).
    """
    return _mcp_json(
        await _ops(ctx).table_column_counts(table, schema, database, max_columns)
    )


@mcp.tool()
async def search_objects(
    ctx: Context[ServerSession, AppContext],
    name_pattern: str,
    database: str | None = None,
    object_types: str | None = None,
) -> str:
    """
    Search tables, views, and procedures by name pattern.

    Args:
        name_pattern: Partial name (e.g. PACKET, USP_SJWEB).
        database: Database to search.
        object_types: Optional filter (e.g. USER_TABLE, SQL_STORED_PROCEDURE).
    """
    return _mcp_json(
        await _ops(ctx).search_objects(name_pattern, database, object_types)
    )


@mcp.tool()
async def execute_query(
    ctx: Context[ServerSession, AppContext],
    sql: str,
    database: str | None = None,
) -> str:
    """
    Execute read-only T-SQL (SELECT / WITH). Results capped by MSSQL_MAX_ROWS.

    Use schema-qualified names. Cross-database: OtherDb.schema.table if permitted.

    Args:
        sql: T-SQL query.
        database: Database context for the connection.
    """
    result = await _ops(ctx).execute_query(sql, database)
    if not result.get("ok"):
        return f"**Query rejected:** {result.get('error', 'Unknown error')}"
    return f"**Database:** {result['database']}\n\n{result['result']['markdown']}"


@mcp.tool()
async def execute_parameterized_query(
    ctx: Context[ServerSession, AppContext],
    sql: str,
    parameters: list[str | int | float | bool | None],
    database: str | None = None,
) -> str:
    """
    Parameterized read query (? placeholders, pyodbc style).

    Args:
        sql: T-SQL with ? placeholders.
        parameters: Values in order.
        database: Database context.
    """
    result = await _ops(ctx).execute_query(sql, database, parameters)
    if not result.get("ok"):
        return f"**Query rejected:** {result.get('error', 'Unknown error')}"
    return f"**Database:** {result['database']}\n\n{result['result']['markdown']}"


@mcp.tool()
async def get_database_info(
    ctx: Context[ServerSession, AppContext],
    database: str | None = None,
) -> str:
    """
    Database name, server, login, version snippet, and MCP config (no secrets).

    Args:
        database: Database to connect to for DB_NAME() and size stats.
    """
    result = await _ops(ctx).get_database_info(database)
    if not result.get("ok"):
        return f"**Error:** {result.get('error', 'Unknown error')}"
    body = result["server_info"]["markdown"]
    size_body = result["size"]["markdown"]
    meta = result["configuration"]
    return (
        f"{body}\n\n**Size:**\n{size_body}\n\n"
        f"**Configuration:**\n```json\n{json.dumps(meta, indent=2)}\n```"
    )


# --- MCP prompts (production workflows) ---


@mcp.prompt()
def explore_database_prompt(database: str | None = None) -> str:
    """Step-by-step workflow to discover schemas, tables, and sample data in a database."""
    settings = get_settings()
    db = database or settings.database_catalog()[0].name
    return explore_database(db, settings)


@mcp.prompt()
def analyze_table_prompt(
    table: str,
    schema: str = "dbo",
    database: str | None = None,
) -> str:
    """Analyze one table: schema, row count, nulls, samples, and insights."""
    settings = get_settings()
    db = database or next(d.name for d in settings.database_catalog() if d.is_default)
    return analyze_table(db, schema, table, settings)


@mcp.prompt()
def packet_master_analysis_prompt(database: str = "SJSINGLE") -> str:
    """Diamond packet/stone analysis workflow for Single.PACKET_MASTER."""
    return packet_master_analysis(database, get_settings())


@mcp.prompt()
def performance_audit_prompt(database: str | None = None) -> str:
    """Find slow stored procedures, missing indexes, and Query Store hotspots."""
    settings = get_settings()
    db = database or next(d.name for d in settings.database_catalog() if d.is_default)
    return performance_audit(db, settings)


@mcp.prompt()
def data_quality_audit_prompt(
    table: str,
    schema: str = "dbo",
    database: str | None = None,
) -> str:
    """Data quality audit: nulls, duplicates, invalid values."""
    settings = get_settings()
    db = database or next(d.name for d in settings.database_catalog() if d.is_default)
    return data_quality_audit(db, schema, table, settings)


@mcp.prompt()
def safe_adhoc_query_prompt(user_question: str, database: str | None = None) -> str:
    """Answer a business question using safe read-only SQL discovery and execution."""
    settings = get_settings()
    db = database or next(d.name for d in settings.database_catalog() if d.is_default)
    return safe_adhoc_query(db, user_question, settings)


@mcp.prompt()
def compare_databases_prompt(database_a: str, database_b: str) -> str:
    """Compare schemas and row counts between two databases on the same server."""
    return compare_databases(database_a, database_b, get_settings())


@mcp.prompt()
def production_healthcheck_prompt(database: str | None = None) -> str:
    """Production health check: connectivity, size, sessions, backups."""
    settings = get_settings()
    db = database or next(d.name for d in settings.database_catalog() if d.is_default)
    return production_healthcheck(db, settings)


@mcp.prompt()
def stored_procedure_review_prompt(
    database: str | None = None,
    schema: str | None = None,
) -> str:
    """Review top slow stored procedures and suggest optimizations."""
    settings = get_settings()
    db = database or next(d.name for d in settings.database_catalog() if d.is_default)
    return stored_procedure_review(db, schema, settings)


@mcp.prompt()
def multi_database_overview_prompt() -> str:
    """Overview of all configured databases and when to use each."""
    settings = get_settings()
    catalog = settings.database_catalog()
    lines = [
        "You have access to multiple databases on one SQL Server via MCP.\n",
        f"**Server:** `{settings.mssql_server}:{settings.mssql_port}`\n",
        "## Configured databases\n",
    ]
    for db in catalog:
        tag = " **(default)**" if db.is_default else ""
        desc = f" — {db.description}" if db.description else ""
        lines.append(f"- `{db.name}`{tag}{desc}\n")
    lines.append(
        "\n## How to work\n"
        "1. Call `list_databases()` to see configured vs on-server DBs.\n"
        "2. Pass `database=\"Name\"` on every tool.\n"
        "3. Use cross-db SQL only when needed: `OtherDb.schema.table`.\n"
        "4. Pick a prompt: explore_database, performance_audit, packet_master_analysis, etc.\n"
    )
    return "".join(lines)


def main() -> None:
    settings = get_settings()
    dbs = ", ".join(db.name for db in settings.database_catalog())
    logger.info(
        "Starting %s → %s:%s databases=[%s] (transport=%s)",
        settings.mcp_server_name,
        settings.mssql_server,
        settings.mssql_port,
        dbs,
        settings.mcp_transport,
    )
    if settings.mcp_transport == "streamable-http":
        mcp.run(transport="streamable-http")
    else:
        logger.info("stdio mode: waiting for MCP client (e.g. Cursor).")
        mcp.run(transport="stdio")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        logger.info("MCP server stopped.")
        raise SystemExit(0) from None
