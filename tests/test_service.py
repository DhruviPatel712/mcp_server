"""Tests for SqlServerOperations.invoke_tool dispatch."""

import pytest

from sqlserver_mcp.service import SqlServerOperations


class _FakeRegistry:
    pass


@pytest.mark.asyncio
async def test_invoke_unknown_tool():
    ops = SqlServerOperations(_FakeRegistry(), object())  # type: ignore[arg-type]
    result = await ops.invoke_tool("not_a_tool", {})
    assert result["ok"] is False
    assert "Unknown tool" in result["error"]


@pytest.mark.asyncio
async def test_run_text_empty():
    ops = SqlServerOperations(_FakeRegistry(), object())  # type: ignore[arg-type]
    result = await ops.run_text("   ")
    assert result["ok"] is False
    assert "empty" in result["error"].lower()


@pytest.mark.asyncio
async def test_run_text_non_sql_auto():
    ops = SqlServerOperations(_FakeRegistry(), object())  # type: ignore[arg-type]
    result = await ops.run_text("how many rows in packet master", mode="auto")
    assert result["ok"] is False
    assert "SQL" in result["error"] or "invoke" in result["error"]
