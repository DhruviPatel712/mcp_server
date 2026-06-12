"""SQL validation and safety guards."""

from __future__ import annotations

import re
from enum import Enum

# Strip comments and normalize whitespace for analysis
_COMMENT_BLOCK = re.compile(r"/\*.*?\*/", re.DOTALL)
_COMMENT_LINE = re.compile(r"--[^\n]*")
_STRING_LITERAL = re.compile(r"'(?:''|[^'])*'")


class QueryMode(str, Enum):
    READ = "read"
    WRITE = "write"


# Blocked even when writes are allowed (destructive / admin)
_BLOCKED_ALWAYS = frozenset(
    {
        "DROP",
        "TRUNCATE",
        "ALTER",
        "CREATE",
        "EXEC",
        "EXECUTE",
        "SP_",
        "XP_",
        "GRANT",
        "REVOKE",
        "DENY",
        "BACKUP",
        "RESTORE",
        "SHUTDOWN",
        "DBCC",
        "KILL",
        "RECONFIGURE",
    }
)

# Allowed only when mssql_allow_write=true
_WRITE_KEYWORDS = frozenset(
    {
        "INSERT",
        "UPDATE",
        "DELETE",
        "MERGE",
    }
)

# Read mode: only these statement starters are allowed
_READ_STARTERS = frozenset({"SELECT", "WITH", "SHOW", "DESCRIBE", "EXPLAIN"})


class QueryValidationError(ValueError):
    """Raised when a query fails security validation."""


def _strip_literals(sql: str) -> str:
    return _STRING_LITERAL.sub("''", sql)


def _normalize(sql: str) -> str:
    cleaned = _COMMENT_BLOCK.sub(" ", sql)
    cleaned = _COMMENT_LINE.sub(" ", cleaned)
    cleaned = _strip_literals(cleaned)
    return " ".join(cleaned.split()).upper()


def _first_keyword(normalized: str) -> str:
    token = normalized.split(None, 1)[0] if normalized else ""
    return token.rstrip("(")


def _contains_blocked(normalized: str) -> str | None:
    for keyword in _BLOCKED_ALWAYS:
        if keyword.endswith("_"):
            if re.search(rf"\b{re.escape(keyword)}", normalized):
                return keyword
        elif re.search(rf"\b{re.escape(keyword)}\b", normalized):
            return keyword
    return None


def validate_query(sql: str, *, allow_write: bool) -> QueryMode:
    """
    Validate SQL before execution.

    Returns QueryMode.READ or QueryMode.WRITE.
    Raises QueryValidationError on unsafe or disallowed statements.
    """
    if not sql or not sql.strip():
        raise QueryValidationError("Query cannot be empty.")

    normalized = _normalize(sql)
    blocked = _contains_blocked(normalized)
    if blocked:
        raise QueryValidationError(
            f"Statement contains blocked keyword: {blocked}. "
            "DDL, admin, and dynamic SQL are not permitted."
        )

    starter = _first_keyword(normalized)

    for write_kw in _WRITE_KEYWORDS:
        if re.search(rf"\b{write_kw}\b", normalized):
            if not allow_write:
                raise QueryValidationError(
                    f"Write operations ({write_kw}) are disabled. "
                    "Set MSSQL_ALLOW_WRITE=true to enable."
                )
            return QueryMode.WRITE

    if starter in _READ_STARTERS:
        return QueryMode.READ

    if allow_write and starter in {"INSERT", "UPDATE", "DELETE", "MERGE"}:
        return QueryMode.WRITE

    raise QueryValidationError(
        f"Only read queries are allowed (got '{starter or 'unknown'}'). "
        "Use SELECT / WITH for reads, or enable MSSQL_ALLOW_WRITE for mutations."
    )


def enforce_row_limit(sql: str, max_rows: int) -> str:
    """Append TOP if no TOP/OFFSET/FETCH present (SQL Server)."""
    normalized = _normalize(sql)
    if re.search(r"\b(TOP|OFFSET|FETCH)\b", normalized):
        return sql.strip().rstrip(";")

    # INSERT TOP after SELECT (simple case)
    if normalized.startswith("SELECT "):
        return re.sub(
            r"(?i)^\s*SELECT\s+",
            f"SELECT TOP ({max_rows}) ",
            sql.strip().rstrip(";"),
            count=1,
        )
    return sql.strip().rstrip(";")
