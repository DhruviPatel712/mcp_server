import pytest

from sqlserver_mcp.security import QueryValidationError, validate_query


def test_select_allowed_read_only():
    mode = validate_query("SELECT * FROM dbo.Products", allow_write=False)
    assert mode.value == "read"


def test_drop_blocked():
    with pytest.raises(QueryValidationError, match="DROP"):
        validate_query("DROP TABLE dbo.Products", allow_write=True)


def test_insert_blocked_without_write_flag():
    with pytest.raises(QueryValidationError, match="Write operations"):
        validate_query("INSERT INTO dbo.Products (Name) VALUES ('x')", allow_write=False)


def test_insert_allowed_with_write_flag():
    mode = validate_query("INSERT INTO dbo.Products (Name) VALUES ('x')", allow_write=True)
    assert mode.value == "write"


def test_exec_blocked():
    with pytest.raises(QueryValidationError):
        validate_query("EXEC sp_help", allow_write=False)
