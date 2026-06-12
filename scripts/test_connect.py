"""Diagnose ODBC connection (run from project root)."""
from sqlserver_mcp.config import Settings, get_settings

s = get_settings()
pwd = s.mssql_password.get_secret_value()
print("user:", s.mssql_user)
print("password length:", len(pwd))
print("password repr:", repr(pwd))

import pyodbc

cs = s.connection_string()
try:
    pyodbc.connect(cs, autocommit=False, timeout=5).close()
    print("connection_string(): OK")
except Exception as e:
    print("connection_string(): FAIL", e)
