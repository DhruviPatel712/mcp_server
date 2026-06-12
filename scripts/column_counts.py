"""Non-null counts per column for Single.PACKET_MASTER."""
from sqlserver_mcp.config import get_settings
import pyodbc

get_settings.cache_clear()
s = get_settings()
conn = pyodbc.connect(s.connection_string(), autocommit=True)
cur = conn.cursor()
cur.execute(
    """
    SELECT COLUMN_NAME, ORDINAL_POSITION
    FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = 'Single' AND TABLE_NAME = 'PACKET_MASTER'
    ORDER BY ORDINAL_POSITION
    """
)
cols = cur.fetchall()
cur.execute("SELECT COUNT(*) FROM Single.PACKET_MASTER")
total = cur.fetchone()[0]
print(f"Total rows: {total}")
print(f"Total columns: {len(cols)}")
print(f"{'#':<4} {'COLUMN_NAME':<32} {'NON_NULL':>10} {'NULL':>10} {'FILL_%':>8}")
print("-" * 70)
for name, pos in cols:
    cur.execute(f"SELECT COUNT([{name}]) FROM Single.PACKET_MASTER")
    nn = cur.fetchone()[0]
    nulls = total - nn
    pct = round(100.0 * nn / total, 1) if total else 0
    print(f"{pos:<4} {name:<32} {nn:>10} {nulls:>10} {pct:>7.1f}%")
conn.close()
