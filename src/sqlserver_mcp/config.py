"""Environment-based configuration for SQL Server MCP (multi-database)."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _odbc_brace(value: str) -> str:
    """Brace-wrap a value for ODBC connection strings (handles @, $, !, ;, etc.)."""
    return "{" + value.replace("}", "}}") + "}"


def find_env_file() -> Path | None:
    """Locate .env for Cursor MCP."""
    if explicit := os.environ.get("SQLSERVER_MCP_ENV_FILE"):
        path = Path(explicit)
        if path.is_file():
            return path

    if root := os.environ.get("SQLSERVER_MCP_ROOT"):
        path = Path(root) / ".env"
        if path.is_file():
            return path

    cwd_env = Path.cwd() / ".env"
    if cwd_env.is_file():
        return cwd_env

    for parent in Path(__file__).resolve().parents:
        if (parent / "pyproject.toml").is_file():
            candidate = parent / ".env"
            return candidate if candidate.is_file() else None

    return None


def find_databases_config_file() -> Path | None:
    """Locate databases.json (multi-database catalog)."""
    if explicit := os.environ.get("SQLSERVER_MCP_DATABASES_FILE"):
        path = Path(explicit)
        if path.is_file():
            return path

    candidates: list[Path] = []
    if root := os.environ.get("SQLSERVER_MCP_ROOT"):
        candidates.append(Path(root) / "databases.json")
    candidates.append(Path.cwd() / "databases.json")
    for parent in Path(__file__).resolve().parents:
        if (parent / "pyproject.toml").is_file():
            candidates.append(parent / "databases.json")
            break

    for path in candidates:
        if path.is_file():
            return path
    return None


@dataclass(frozen=True)
class DatabaseInfo:
    name: str
    description: str = ""
    is_default: bool = False
    allow_write: bool | None = None
    tags: tuple[str, ...] = ()

    @classmethod
    def from_mapping(cls, data: dict) -> DatabaseInfo:
        name = str(data["name"]).strip()
        tags = data.get("tags") or []
        return cls(
            name=name,
            description=str(data.get("description", "")),
            is_default=bool(data.get("default", False)),
            allow_write=data.get("allow_write"),
            tags=tuple(str(t) for t in tags),
        )


class Settings(BaseSettings):
    """Settings from environment variables and optional databases.json."""

    model_config = SettingsConfigDict(
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Connection (shared across all databases on this server)
    mssql_server: str = Field(default="localhost")
    mssql_port: int = Field(default=1433, ge=1, le=65535)
    mssql_database: str = Field(
        default="master",
        description="Default database when database param omitted (legacy MSSQL_DATABASE)",
    )
    mssql_databases: str = Field(
        default="",
        description="Comma-separated database names on the same server",
    )
    mssql_user: str = Field(default="sa")
    mssql_password: SecretStr = Field(default=SecretStr(""))
    mssql_driver: str = Field(default="ODBC Driver 18 for SQL Server")

    mssql_encrypt: bool = Field(default=True)
    mssql_trust_server_certificate: bool = Field(default=True)

    # Multi-database access control
    mssql_allow_any_database: bool = Field(
        default=False,
        description="Allow connecting to any DB on the server (not only catalog)",
    )

    # Safety (global default; per-database override in databases.json)
    mssql_allow_write: bool = Field(default=False)
    mssql_max_rows: int = Field(default=1000, ge=1, le=100_000)
    mssql_query_timeout: int = Field(default=30, ge=1, le=600)
    mssql_pool_size: int = Field(default=3, ge=1, le=20)

    # MCP
    mcp_server_name: str = Field(default="sqlserver-mcp")
    mcp_transport: str = Field(default="stdio")
    mcp_http_host: str = Field(default="127.0.0.1")
    mcp_http_port: int = Field(default=8765, ge=1, le=65535)

    # REST API (for Node.js / other HTTP clients)
    mcp_api_host: str = Field(default="127.0.0.1")
    mcp_api_port: int = Field(default=8766, ge=1, le=65535)
    mcp_api_key: SecretStr = Field(
        default=SecretStr(""),
        description="If set, clients must send header X-API-Key",
    )
    mcp_api_cors_origins: str = Field(
        default="*",
        description="Comma-separated CORS origins for REST API",
    )

    @field_validator("mcp_transport")
    @classmethod
    def validate_transport(cls, value: str) -> str:
        allowed = {"stdio", "streamable-http"}
        normalized = value.strip().lower()
        if normalized not in allowed:
            raise ValueError(f"mcp_transport must be one of {allowed}")
        return normalized

    def connection_string(self, database: str | None = None) -> str:
        """Build pyodbc connection string for a specific database."""
        db = database or self.mssql_database
        pwd = self.mssql_password.get_secret_value()
        parts = [
            f"DRIVER={{{self.mssql_driver}}}",
            f"SERVER={self.mssql_server},{self.mssql_port}",
            f"DATABASE={db}",
            f"UID={_odbc_brace(self.mssql_user)}",
            f"PWD={_odbc_brace(pwd)}",
            f"Encrypt={'yes' if self.mssql_encrypt else 'no'}",
            (
                "TrustServerCertificate=yes"
                if self.mssql_trust_server_certificate
                else "TrustServerCertificate=no"
            ),
            f"Connection Timeout={self.mssql_query_timeout}",
        ]
        return ";".join(parts)

    def database_catalog(self) -> list[DatabaseInfo]:
        """Resolved list of databases from databases.json, MSSQL_DATABASES, or MSSQL_DATABASE."""
        from_file = self._load_databases_json()
        if from_file:
            return self._normalize_defaults(from_file)

        if self.mssql_databases.strip():
            names = [n.strip() for n in re.split(r"[,;\s]+", self.mssql_databases) if n.strip()]
            catalog = [
                DatabaseInfo(
                    name=name,
                    is_default=(name.lower() == self.mssql_database.lower()),
                )
                for name in names
            ]
            return self._normalize_defaults(catalog)

        return [
            DatabaseInfo(
                name=self.mssql_database,
                description="Default database from MSSQL_DATABASE",
                is_default=True,
            )
        ]

    def _load_databases_json(self) -> list[DatabaseInfo] | None:
        path = find_databases_config_file()
        if not path:
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
        entries = raw.get("databases", raw if isinstance(raw, list) else [])
        catalog = [DatabaseInfo.from_mapping(item) for item in entries]
        default_name = raw.get("default_database")
        if default_name:
            catalog = [
                DatabaseInfo(
                    name=db.name,
                    description=db.description,
                    is_default=db.name.lower() == str(default_name).lower(),
                    allow_write=db.allow_write,
                    tags=db.tags,
                )
                for db in catalog
            ]
        return catalog

    @staticmethod
    def _normalize_defaults(catalog: list[DatabaseInfo]) -> list[DatabaseInfo]:
        if not catalog:
            raise ValueError("At least one database must be configured.")
        defaults = [db for db in catalog if db.is_default]
        if len(defaults) > 1:
            raise ValueError("Only one database can be marked as default.")
        if not defaults:
            catalog = [
                DatabaseInfo(
                    name=catalog[0].name,
                    description=catalog[0].description,
                    is_default=True,
                    allow_write=catalog[0].allow_write,
                    tags=catalog[0].tags,
                ),
                *[
                    DatabaseInfo(
                        name=db.name,
                        description=db.description,
                        is_default=False,
                        allow_write=db.allow_write,
                        tags=db.tags,
                    )
                    for db in catalog[1:]
                ],
            ]
        return catalog


@lru_cache
def get_settings() -> Settings:
    env_path = find_env_file()
    if env_path:
        return Settings(_env_file=env_path)
    return Settings()
