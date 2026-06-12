"""
REST API for SQL Server MCP — call from Node.js or any HTTP client.

Run: python -m sqlserver_mcp.api
     uv run sqlserver-mcp-api
"""

from __future__ import annotations

import logging
import sys
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
import uvicorn

from sqlserver_mcp.config import get_settings
from sqlserver_mcp.registry import DatabaseRegistry
from sqlserver_mcp.service import SqlServerOperations

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger("sqlserver_mcp.api")


class InvokeRequest(BaseModel):
    tool: str = Field(..., description="Tool name, e.g. execute_query, list_tables")
    arguments: dict[str, Any] = Field(default_factory=dict)


class RunTextRequest(BaseModel):
    text: str = Field(..., description="SQL query or other input text")
    database: str | None = None
    mode: str = Field(
        default="auto",
        description="auto | sql — auto detects SELECT/WITH",
    )


class QueryRequest(BaseModel):
    sql: str
    database: str | None = None
    parameters: list[Any] | None = None


def _verify_api_key(
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> None:
    settings = get_settings()
    expected = settings.mcp_api_key.get_secret_value()
    if not expected:
        return
    if x_api_key != expected:
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key")


@asynccontextmanager
async def lifespan(app: FastAPI):
    from sqlserver_mcp.config import find_env_file

    settings = get_settings()
    registry = DatabaseRegistry(settings)
    try:
        registry.initialize()
    except Exception as exc:
        env_path = find_env_file()
        logger.error("Failed to initialize database pools: %s", exc)
        logger.error("Config: .env=%s", env_path or "(not found)")
        raise
    app.state.ops = SqlServerOperations(registry, settings)
    app.state.registry = registry
    logger.info(
        "REST API ready on %s:%s",
        settings.mcp_api_host,
        settings.mcp_api_port,
    )
    yield
    registry.close()
    logger.info("REST API shutdown complete.")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="SQL Server MCP API",
        description="HTTP API for Node.js and other clients. Same capabilities as MCP tools.",
        version="1.0.0",
        lifespan=lifespan,
    )
    origins = [
        o.strip()
        for o in settings.mcp_api_cors_origins.split(",")
        if o.strip()
    ]
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins if "*" not in origins else ["*"],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
    return app


app = create_app()


def _ops() -> SqlServerOperations:
    return app.state.ops


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/v1/databases", dependencies=[Depends(_verify_api_key)])
async def list_databases() -> dict[str, Any]:
    return await _ops().list_databases()


@app.post("/api/v1/query", dependencies=[Depends(_verify_api_key)])
async def run_query(body: QueryRequest) -> dict[str, Any]:
    return await _ops().execute_query(
        body.sql,
        database=body.database,
        parameters=body.parameters,
    )


@app.post("/api/v1/invoke", dependencies=[Depends(_verify_api_key)])
async def invoke(body: InvokeRequest) -> dict[str, Any]:
    """Call any MCP tool by name with a JSON arguments object."""
    return await _ops().invoke_tool(body.tool, body.arguments)


@app.post("/api/v1/run", dependencies=[Depends(_verify_api_key)])
async def run_text(body: RunTextRequest) -> dict[str, Any]:
    """
    Main endpoint for other projects: send text (usually SQL), get JSON back.

    Example: { "text": "SELECT TOP 5 * FROM dbo.MyTable", "database": "SJSINGLE" }
    """
    return await _ops().run_text(
        body.text,
        database=body.database,
        mode=body.mode,
    )


def main() -> None:
    settings = get_settings()
    logger.info(
        "Starting REST API on http://%s:%s",
        settings.mcp_api_host,
        settings.mcp_api_port,
    )
    uvicorn.run(
        "sqlserver_mcp.api:app",
        host=settings.mcp_api_host,
        port=settings.mcp_api_port,
        reload=False,
    )


if __name__ == "__main__":
    main()
