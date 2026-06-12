"""Tests for multi-database configuration."""

import json
from pathlib import Path

import pytest

from sqlserver_mcp.config import DatabaseInfo, Settings


def test_database_catalog_from_comma_list(monkeypatch):
    monkeypatch.setenv("MSSQL_DATABASE", "SJSINGLE")
    monkeypatch.setenv("MSSQL_DATABASES", "SJSINGLE, SJWEB, WEBCRM")
    monkeypatch.delenv("SQLSERVER_MCP_DATABASES_FILE", raising=False)
    s = Settings()
    catalog = s.database_catalog()
    assert len(catalog) == 3
    assert catalog[0].name == "SJSINGLE"
    assert catalog[0].is_default


def test_database_catalog_from_json(tmp_path, monkeypatch):
    cfg = tmp_path / "databases.json"
    cfg.write_text(
        json.dumps(
            {
                "default_database": "DB2",
                "databases": [
                    {"name": "DB1", "description": "first"},
                    {"name": "DB2", "description": "second", "default": True},
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("SQLSERVER_MCP_DATABASES_FILE", str(cfg))
    monkeypatch.setenv("MSSQL_DATABASE", "ignored")
    s = Settings()
    catalog = s.database_catalog()
    assert [db.name for db in catalog] == ["DB1", "DB2"]
    assert catalog[1].is_default
    assert catalog[1].description == "second"


def test_single_database_fallback():
    s = Settings(
        mssql_database="OnlyOne",
        mssql_databases="",
    )
    catalog = s.database_catalog()
    assert len(catalog) == 1
    assert catalog[0].name == "OnlyOne"
    assert catalog[0].is_default


def test_connection_string_per_database():
    s = Settings(mssql_server="host", mssql_port=1433, mssql_database="A")
    cs = s.connection_string("OtherDB")
    assert "DATABASE=OtherDB" in cs
    assert "SERVER=host,1433" in cs
