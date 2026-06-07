"""
One-shot diagnostic for the C4 SQL-injection fix.

Tests the new _build_where_clause + _validate_identifier path WITHOUT touching
a real database. Captures the SQL + params that would be sent to the cursor
via a mock and asserts the values are bound as parameters, not spliced in.

Run from project root:  python _diag_c4.py
"""
import sys
from unittest.mock import MagicMock, patch

# Force fresh import
for mod in ("db_client", "main"):
    if mod in sys.modules:
        del sys.modules[mod]
import db_client

sys.stdout.reconfigure(encoding="utf-8")

print("=" * 60)
print("C4 SQL Injection Diagnostic")
print("=" * 60)


def expect_value(label, got, want):
    ok = got == want
    mark = "OK  " if ok else "FAIL"
    print(f"  [{mark}] {label}: got={got!r}, want={want!r}")
    return ok


def expect_raises(label, fn, exc_type=ValueError):
    try:
        fn()
    except exc_type as e:
        print(f"  [OK  ] {label}: raised {exc_type.__name__}: {e}")
        return True
    except Exception as e:
        print(f"  [FAIL] {label}: raised {type(e).__name__} (not {exc_type.__name__}): {e}")
        return False
    print(f"  [FAIL] {label}: no exception raised")
    return False


# ─── 1. Happy path: IN with multiple values ───────────────────────────────
print("\n[1] Happy path — IN clause with 3 string values")
sql, params = db_client._build_where_clause([
    {"field": "BUKRS", "op": "IN", "values": ["1000", "2000", "3000"]},
])
ok1 = expect_value("sql", sql, "[BUKRS] IN (?, ?, ?)")
ok2 = expect_value("params", params, ["1000", "2000", "3000"])

# ─── 2. Range: >= and <= with single value ────────────────────────────────
print("\n[2] Range — >= and <= with one value each")
sql, params = db_client._build_where_clause([
    {"field": "GJAHR", "op": ">=", "values": ["2024"]},
    {"field": "GJAHR", "op": "<=", "values": ["2026"]},
])
ok3 = expect_value("sql", sql, "[GJAHR] >= ? AND [GJAHR] <= ?")
ok4 = expect_value("params", params, ["2024", "2026"])

# ─── 3. SQL injection attempt via VALUE (apostrophe, OR, DROP) ──────────
print("\n[3] SQL injection attempt — value contains apostrophe + ' OR 1=1'")
malicious_value = "1' OR '1'='1'; DROP TABLE SAP_BSEG; --"
sql, params = db_client._build_where_clause([
    {"field": "BUKRS", "op": "=", "values": [malicious_value]},
])
ok5 = expect_value("sql", sql, "[BUKRS] = ?")
ok6 = expect_value("params[0] (whole string, not parsed)", params[0], malicious_value)
# Critical: the value must NOT appear inside the SQL string
ok7 = "DROP TABLE" not in sql
print(f"  [{'OK  ' if ok7 else 'FAIL'}] 'DROP TABLE' substring not in SQL: {ok7}")

# ─── 4. SQL injection attempt via FIELD NAME ─────────────────────────────
print("\n[4] SQL injection attempt — field name with brackets/semicolons")
ok8 = expect_raises(
    "field name with bracket + DROP",
    lambda: db_client._validate_identifier("BUKRS]; DROP TABLE x; --", "field name"),
)

# ─── 5. Disallowed operator ──────────────────────────────────────────────
print("\n[5] Disallowed operator — UNION SELECT")
ok9 = expect_raises(
    "op=UNION",
    lambda: db_client._build_where_clause([
        {"field": "BUKRS", "op": "UNION", "values": ["x"]},
    ]),
)

# ─── 6. IN with empty values ─────────────────────────────────────────────
print("\n[6] IN with empty values — must raise (was silently '1=1' before)")
ok10 = expect_raises(
    "IN with values=[]",
    lambda: db_client._build_where_clause([
        {"field": "BUKRS", "op": "IN", "values": []},
    ]),
)

# ─── 7. = with multiple values (semantic error) ──────────────────────────
print("\n[7] = with two values — must raise")
ok11 = expect_raises(
    "= with values=[1, 2]",
    lambda: db_client._build_where_clause([
        {"field": "BUKRS", "op": "=", "values": [1, 2]},
    ]),
)

# ─── 8. Empty conditions list → '1=1' (REPLACE-ALL behavior) ─────────────
print("\n[8] Empty conditions — yields '1=1' (preserves pre-C4 REPLACE-all)")
sql, params = db_client._build_where_clause([])
ok12 = expect_value("sql", sql, "1=1")
ok13 = expect_value("params", params, [])

# ─── 9. Full delete_and_insert with a mocked cursor — verify exec args ──
print("\n[9] Full delete_and_insert with mocked cursor — verify cursor.execute args")
mock_cursor = MagicMock()
mock_cursor.rowcount = 5
mock_conn = MagicMock()
mock_conn.cursor.return_value = mock_cursor
db = db_client.DatabaseClient.__new__(db_client.DatabaseClient)
db.conn = mock_conn
db.cursor = mock_cursor
db._current_table = "T"

# Skip the date column detection
db._detect_date_columns = lambda t: set()

# Mock insert path to also succeed without hitting a real DB
# We only care that the DELETE call uses the right SQL + params.
malicious = "1000'; DROP TABLE SAP_BSEG; --"
# Also include a value with embedded semicolon to stress the param binding
result = db.delete_and_insert(
    "SAP_BSEG",
    ["BUKRS", "BELNR"],
    [{"BUKRS": "1000", "BELNR": "abc"}],
    delete_conditions=[{"field": "BUKRS", "op": "IN", "values": [malicious, "2000"]}],
    batch_size=10,
)

# Find the first cursor.execute call (the DELETE)
delete_calls = [c for c in mock_cursor.execute.call_args_list
                if c.args and "DELETE" in c.args[0]]
if not delete_calls:
    print("  [FAIL] No DELETE call observed")
    ok14 = False
else:
    sql_arg, params_arg = delete_calls[0].args
    ok14 = expect_value("DELETE sql", sql_arg, "DELETE FROM [SAP_BSEG] WHERE [BUKRS] IN (?, ?)")
    ok15 = expect_value("DELETE params", params_arg, [malicious, "2000"])
    ok16 = "DROP TABLE" not in sql_arg
    print(f"  [{'OK  ' if ok16 else 'FAIL'}] 'DROP TABLE' substring not in SQL: {ok16}")
    ok14 = ok14 and ok15 and ok16

# ─── 10. Bad conditions → operation fails (not silently swallowed) ───────
print("\n[10] Invalid conditions — operation must fail, not silently proceed")
mock_cursor.reset_mock()
result = db.delete_and_insert(
    "SAP_BSEG",
    ["BUKRS"],
    [{"BUKRS": "1000"}],
    delete_conditions=[{"field": "BUKRS]; DROP TABLE x; --", "op": "=", "values": ["1"]}],
    batch_size=10,
)
ok17 = result.get("success") is False
print(f"  [{'OK  ' if ok17 else 'FAIL'}] result.success is False: {ok17}")
ok18 = "Invalid" in (result.get("message", "") or "")
print(f"  [{'OK  ' if ok18 else 'FAIL'}] result.message mentions 'Invalid': {ok18}")
ok19 = not any("DROP TABLE" in (c.args[0] if c.args else "")
              for c in mock_cursor.execute.call_args_list)
print(f"  [{'OK  ' if ok19 else 'FAIL'}] no 'DROP TABLE' reached cursor.execute: {ok19}")

# ─── Summary ────────────────────────────────────────────────────────────
results = [ok1, ok2, ok3, ok4, ok5, ok6, ok7, ok8, ok9, ok10, ok11, ok12, ok13, ok14,
           ok17, ok18, ok19]
passed = sum(results)
print()
print("=" * 60)
print(f"Result: {passed}/{len(results)} checks passed")
print("=" * 60)
if passed == len(results):
    print("✓ C4 fix verified — values are bound as ? parameters, never spliced")
    print("  into SQL; field names and operators are validated at the boundary.")
    sys.exit(0)
else:
    print("✗ Some checks failed — re-read the assertions and code.")
    sys.exit(1)
