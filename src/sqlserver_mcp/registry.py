"""Multi-database connection registry for a single SQL Server instance."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlserver_mcp.config import DatabaseInfo, Settings
from sqlserver_mcp.database import ConnectionPool, DatabaseService

logger = logging.getLogger(__name__)


class DatabaseNotAllowedError(ValueError):
    """Raised when a database is not in the configured allowlist."""


@dataclass
class ServerDatabaseRow:
    name: str
    state: str
    recovery_model: str
    compatibility_level: int | None
    is_configured: bool


class DatabaseRegistry:
    """Manages one connection pool per configured database on the same server."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._catalog = {db.name.lower(): db for db in settings.database_catalog()}
        self._pools: dict[str, ConnectionPool] = {}

    @property
    def default_database(self) -> str:
        for db in self._settings.database_catalog():
            if db.is_default:
                return db.name
        return self._settings.database_catalog()[0].name

    def configured_databases(self) -> list[DatabaseInfo]:
        return self._settings.database_catalog()

    def resolve_database(self, database: str | None) -> str:
        name = (database or self.default_database).strip()
        if not name:
            raise DatabaseNotAllowedError("Database name cannot be empty.")
        key = name.lower()
        if key in self._catalog:
            return self._catalog[key].name
        if self._settings.mssql_allow_any_database:
            return name
        allowed = ", ".join(db.name for db in self.configured_databases())
        raise DatabaseNotAllowedError(
            f"Database '{name}' is not configured. Allowed: {allowed}. "
            "Set MSSQL_ALLOW_ANY_DATABASE=true to connect to any database on the server."
        )

    def get_database_info(self, database: str | None) -> DatabaseInfo:
        resolved = self.resolve_database(database)
        return self._catalog[resolved.lower()]

    def initialize(self) -> None:
        failures: list[str] = []
        for db in self.configured_databases():
            try:
                pool = ConnectionPool(self._settings, database=db.name)
                pool.initialize()
                self._pools[db.name.lower()] = pool
                logger.info("Pool ready: %s", db.name)
            except Exception as exc:
                failures.append(f"{db.name}: {exc}")
                logger.error("Failed to initialize pool for %s: %s", db.name, exc)
        if not self._pools:
            raise RuntimeError(
                "No database pools could be initialized. " + "; ".join(failures)
            )
        if failures:
            logger.warning("Some databases failed to connect: %s", "; ".join(failures))

    def get_pool(self, database: str | None) -> ConnectionPool:
        name = self.resolve_database(database)
        pool = self._pools.get(name.lower())
        if pool is None:
            if not self._settings.mssql_allow_any_database:
                raise DatabaseNotAllowedError(
                    f"Database '{name}' is allowed but has no active pool (startup failed)."
                )
            pool = ConnectionPool(self._settings, database=name)
            pool.initialize()
            self._pools[name.lower()] = pool
        return pool

    def get_service(self, database: str | None) -> DatabaseService:
        db_info = self.get_database_info(database)
        pool = self.get_pool(database)
        allow_write = (
            db_info.allow_write
            if db_info.allow_write is not None
            else self._settings.mssql_allow_write
        )
        return DatabaseService(
            pool,
            self._settings,
            database_name=db_info.name,
            allow_write=allow_write,
        )

    def list_server_databases(self) -> list[ServerDatabaseRow]:
        """List all user databases on the server (via master.sys)."""
        pool = self.get_pool(self.default_database)
        sql = """
            SELECT
                d.name,
                d.state_desc,
                d.recovery_model_desc,
                d.compatibility_level
            FROM master.sys.databases d
            WHERE d.database_id > 4
            ORDER BY d.name
        """
        result = pool.execute(
            sql,
            allow_write=False,
            max_rows=500,
        )
        configured = {db.name.lower() for db in self.configured_databases()}
        return [
            ServerDatabaseRow(
                name=str(row[0]),
                state=str(row[1]),
                recovery_model=str(row[2]),
                compatibility_level=int(row[3]) if row[3] is not None else None,
                is_configured=str(row[0]).lower() in configured,
            )
            for row in result.rows
        ]

    def close(self) -> None:
        for pool in self._pools.values():
            pool.close()
        self._pools.clear()
