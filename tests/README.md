# SAPTableSync Test Suite

This directory contains the project's pytest-based test suite, replacing
the old one-off `_diag_*.py` scripts in the project root.

## Running

From the project root:

```bash
# Activate the project Python (avoid Hermes venv at /c/.../hermes-agent/venv)
# Then:
pytest                        # run everything
pytest -v                     # verbose
pytest tests/test_c4_*.py     # one file
pytest -k "merge"             # by keyword
```

If you don't have pytest in your environment:
```bash
pip install -r requirements.txt
```

## Layout

```
tests/
├── __init__.py                    # make tests/ a package
├── conftest.py                    # env-var setup + mock_db fixture
├── test_c3_auth_smoke.py          # 15 tests — full auth gate (TestClient)
├── test_c4_sql_injection.py       # 44 tests — DELETE WHERE parameterization
└── test_c6_counter_semantics.py   # 17 tests — honest progress counters
```

**Total: 76 tests, all run in <10s with no DB or SAP required.**

## What each file covers

### `test_c3_auth_smoke.py` (C3)
End-to-end smoke tests for the cookie-session auth gate using FastAPI's
`TestClient`. Verifies:
- `/api/auth/login` accepts correct credentials, rejects wrong ones
- `/api/auth/me` reflects the current session state
- Protected routes (`/api/clients`, `/api/table-configs`, `/api/sync/upload`, `/api/rfc/configs`, …)
  return 401 without a session cookie
- Cross-origin POST → 403; same-origin POST passes
- Cross-origin GET is NOT origin-checked (auth gate handles it)
- `/api/auth/logout` clears the session

### `test_c4_sql_injection.py` (C4)
Unit tests for the parameterized `_build_where_clause` and the
`delete_and_insert` input-validation surface. Verifies:
- IN / NOT IN / range / equality clauses produce `?` placeholders
- Malicious values (apostrophe, `OR 1=1`, `DROP TABLE`, `UNION SELECT`)
  are bound as parameters, never spliced into SQL
- `_SQL_IDENT_RE` rejects bad table/field names at the boundary
- `_ALLOWED_OPS` whitelist rejects `UNION`, `SELECT`, `LIKE`, `BETWEEN`, etc.
- `delete_and_insert` propagates bad-input failures (no silent swallow)
- Invalid table_name / all_fields raise `ValueError` before any cursor call

### `test_c6_counter_semantics.py` (C6)
Verifies the "honest counter schema" introduced for the C6 fix.
- `merge_upsert` returns `{success, mode: "merge", processed, inserted: 0,
  deleted: 0, message}` — NO `updated` field
- `delete_and_insert` returns `{success, mode: "replace", processed,
  inserted, deleted, message}` — NO `updated` field
- Empty-data short-circuit (no cursor calls)
- Batch / commit failure handling
- `delete_conditions=None` (the C4-regression fix) skips DELETE cleanly
- Static checks on `main.py` `upload_tasks` init dict and completion
  callbacks (must include `mode`, `total_processed`, `total_inserted`,
  `total_deleted`)

## Mocking strategy

- **C4 / C6** use a `mock_db` fixture (`tests/conftest.py`) that
  constructs a `DatabaseClient` instance with `MagicMock` for `cursor`,
  `conn`, and `_detect_date_columns`. No real DB connection.
- **C3** uses FastAPI's `TestClient` with the real `main.app`. The auth
  gate runs against in-memory bcrypt + Starlette session middleware. No
  DB or SAP calls are triggered by the auth endpoints themselves, so the
  suite is hermetic.

## Env vars

`conftest.py` sets the minimum env vars (SESSION_SECRET, ADMIN_USERNAME,
ADMIN_PASSWORD, etc.) **before** any project module is imported — this
is required because `auth.py` reads them at import time and `main.py`
validates them in its startup event. If you want to override any of them
in your test environment, set them BEFORE running pytest.

## Adding a new test

1. Drop a `test_*.py` file in `tests/`.
2. Use `mock_db` for `DatabaseClient` tests, `TestClient(main.app)` for
   HTTP-level tests.
3. Follow the existing class-based grouping (e.g. `TestMergeUpsertReturnShape`).
4. Run `pytest -v tests/test_your_file.py` until green.
