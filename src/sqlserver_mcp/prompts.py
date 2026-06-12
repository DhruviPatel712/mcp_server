"""Production MCP prompts for SQL Server analysis workflows."""

from __future__ import annotations

from sqlserver_mcp.config import Settings


def _db_list(settings: Settings) -> str:
    lines = []
    for db in settings.database_catalog():
        suffix = f" — {db.description}" if db.description else ""
        tag = " (default)" if db.is_default else ""
        lines.append(f"- `{db.name}`{tag}{suffix}")
    return "\n".join(lines) or "- (none configured)"


def _workflow_header(settings: Settings, database: str) -> str:
    return f"""You are connected to SQL Server via MCP.
**Server:** `{settings.mssql_server}:{settings.mssql_port}`
**Target database:** `{database}`
**Read-only:** {not settings.mssql_allow_write} (never INSERT/UPDATE/DELETE unless user explicitly approves)

**Configured databases on this server:**
{_db_list(settings)}

Always pass `database="{database}"` to MCP tools unless querying another configured database.
Use schema-qualified names (e.g. `Single.PACKET_MASTER`) when the schema is not `dbo`.
"""


def explore_database(database: str, settings: Settings) -> str:
    return _workflow_header(settings, database) + """
## Workflow: explore a database

1. `list_databases()` — confirm target DB is configured and online.
2. `get_database_info(database=...)` — version, size, settings.
3. `list_schemas(database=...)` — find schemas (`Single`, `SJWEB`, `dbo`, etc.).
4. `list_tables(database=..., schema=...)` — discover tables/views.
5. `describe_table(database=..., schema=..., table=...)` — columns, PKs, types.
6. `execute_query` — sample with `SELECT TOP 10 * FROM schema.table`.

Summarize: purpose of main schemas, largest tables, and suggested next questions.
"""


def analyze_table(
    database: str,
    schema: str,
    table: str,
    settings: Settings,
) -> str:
    return _workflow_header(settings, database) + f"""
## Workflow: analyze `{schema}.{table}`

1. `describe_table(database="{database}", schema="{schema}", table="{table}")`
2. Row count: `SELECT COUNT(*) FROM [{schema}].[{table}]`
3. Null profile: `table_column_counts(database="{database}", schema="{schema}", table="{table}")` if available, or sample key columns.
4. `SELECT TOP 20 * FROM [{schema}].[{table}] ORDER BY 1 DESC` for recent/large keys if applicable.
5. Identify PK/FK columns and business-critical fields (status, dates, amounts).

Deliver: column summary, data quality issues, sample insights, and 3 follow-up SQL suggestions.
"""


def packet_master_analysis(database: str, settings: Settings) -> str:
    return _workflow_header(settings, database) + """
## Workflow: diamond packet / stone analysis (SJSINGLE-style)

Primary table: `Single.PACKET_MASTER` (PK: `LOT_CODE`, `SERIAL_NO`).

1. `describe_table(database=..., schema="Single", table="PACKET_MASTER")`
2. Status breakdown: `SELECT STONE_STATUS, COUNT(*) c FROM Single.PACKET_MASTER GROUP BY STONE_STATUS ORDER BY c DESC`
3. Carat distribution: `SELECT CARAT, COUNT(*) c FROM Single.PACKET_MASTER WHERE CARAT IS NOT NULL GROUP BY CARAT ORDER BY c DESC`
4. Stock: filter `STOCK_STATUS`, `STONE_STATUS = 'AVAILABLE'` as needed.
5. Join patterns: `Single.PACKET_STOCK`, `SJWEB.WEB_PACKET_MASTER` via `SERIAL_NO`.

Focus: inventory availability, pricing fields (`GRAP`, `GPER`, `GRATE`), lab/certificate columns, and stones with carat > 1.
"""


def performance_audit(database: str, settings: Settings) -> str:
    return _workflow_header(settings, database) + """
## Workflow: performance audit

1. `get_database_info(database=...)` — confirm Query Store if available.
2. Top procedures by total time:
```sql
SELECT TOP 10
  OBJECT_SCHEMA_NAME(ps.object_id) AS schema_name,
  OBJECT_NAME(ps.object_id) AS procedure_name,
  ps.execution_count,
  CAST(ps.total_elapsed_time / 1000000.0 AS DECIMAL(18,2)) AS total_elapsed_sec,
  CAST(ps.total_elapsed_time / NULLIF(ps.execution_count,0) / 1000.0 AS DECIMAL(18,2)) AS avg_ms
FROM sys.dm_exec_procedure_stats ps
WHERE ps.database_id = DB_ID()
ORDER BY ps.total_elapsed_time DESC
```
3. Missing indexes: query `sys.dm_db_missing_index_details` filtered to `database_id = DB_ID()`.
4. Top Query Store queries if enabled.

Deliver: top 5 optimization targets with index or rewrite recommendations. Do not run DDL.
"""


def data_quality_audit(
    database: str,
    schema: str,
    table: str,
    settings: Settings,
) -> str:
    return _workflow_header(settings, database) + f"""
## Workflow: data quality audit on `{schema}.{table}`

1. `describe_table` + `table_column_counts` for null rates.
2. Duplicate PK check on PK columns.
3. Orphan checks if user provides related tables.
4. Invalid enums: `GROUP BY` on status/code columns.
5. Future dates / negative amounts where applicable.

Report: null-heavy columns, unused columns (>95% null), duplicates, and anomalies.
"""


def safe_adhoc_query(
    database: str,
    user_question: str,
    settings: Settings,
) -> str:
    return _workflow_header(settings, database) + f"""
## User question
{user_question}

## Rules for SQL you generate
- Read-only `SELECT` / `WITH` only.
- Always use `database="{database}"` when calling `execute_query`.
- Qualify objects: `[schema].[table]` or `Database.schema.table` for cross-db.
- Add `TOP (100)` or rely on MCP row cap; avoid `SELECT *` on wide tables—name columns.
- Prefer `execute_parameterized_query` for user-supplied filter values.
- Explain the query briefly before running it.

Steps: discover schema if unsure → write SQL → execute → interpret results for the user.
"""


def compare_databases(db_a: str, db_b: str, settings: Settings) -> str:
    return _workflow_header(settings, settings.mssql_database) + f"""
## Workflow: compare `{db_a}` vs `{db_b}`

1. `list_tables(database="{db_a}")` and `list_tables(database="{db_b}")` — table name diff.
2. For shared tables, compare row counts:
   - `SELECT COUNT(*) FROM schema.table` in each database (use two execute_query calls).
3. `get_database_info` for each database.
4. Note: cross-database queries work as `{db_a}.schema.table` if permissions allow.

Summarize: tables only in A, only in B, and row count deltas for shared names.
"""


def production_healthcheck(database: str, settings: Settings) -> str:
    return _workflow_header(settings, database) + """
## Workflow: production health check

1. `list_databases()` — all configured DBs connected.
2. `get_database_info(database=...)` — version, edition, current DB.
3. Active connections / blocking (lightweight):
```sql
SELECT COUNT(*) AS session_count FROM sys.dm_exec_sessions WHERE database_id = DB_ID()
```
4. Database size:
```sql
SELECT SUM(size)*8/1024 AS size_mb FROM sys.database_files
```
5. Last backup (if permitted):
```sql
SELECT TOP 5 database_name, type, backup_finish_date
FROM msdb.dbo.backupset
WHERE database_name = DB_NAME()
ORDER BY backup_finish_date DESC
```

Flag: offline DBs, missing backups, and dev edition in production.
"""


def stored_procedure_review(
    database: str,
    schema: str | None,
    settings: Settings,
) -> str:
    schema_filter = f"AND OBJECT_SCHEMA_NAME(p.object_id) = '{schema}'" if schema else ""
    return _workflow_header(settings, database) + f"""
## Workflow: stored procedure review

```sql
SELECT TOP 20
  OBJECT_SCHEMA_NAME(p.object_id) AS schema_name,
  OBJECT_NAME(p.object_id) AS procedure_name,
  p.execution_count,
  CAST(p.total_elapsed_time / NULLIF(p.execution_count,0) / 1000.0 AS DECIMAL(18,2)) AS avg_ms
FROM sys.dm_exec_procedure_stats p
WHERE p.database_id = DB_ID() {schema_filter}
ORDER BY p.total_elapsed_time DESC
```

For the worst procedure, use `search_objects` or ask user for definition; recommend indexes and set-based rewrites.
"""
