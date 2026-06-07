"""
Shared pytest fixtures for the SAPTableSync test suite.

Adds the project root to sys.path so `import db_client`, `import auth`,
`import main` all work when tests are run with `pytest` from the project root.

Also sets required env vars BEFORE any app modules are imported — `auth.py`
reads SESSION_SECRET / ADMIN_USERNAME / ADMIN_PASSWORD at import time, and
`main.py` calls `auth.validate_on_startup()` on app startup, both of which
would otherwise raise.
"""
import os
import sys
from pathlib import Path

# ── 1. Test env vars (must be set before any app import) ──────────────────
os.environ.setdefault("SESSION_SECRET", "test-secret-key-not-for-production-1234567890abc")
os.environ.setdefault("ADMIN_USERNAME", "testadmin")
os.environ.setdefault("ADMIN_PASSWORD", "testpassword123")
os.environ.setdefault("COOKIE_SECURE", "false")
os.environ.setdefault("SESSION_MAX_AGE", "3600")
# Other env vars that config.py / main.py may read:
os.environ.setdefault("SAP_APP_SERVER", "test-host")
os.environ.setdefault("SAP_SYSTEM_NUMBER", "00")
os.environ.setdefault("SAP_CLIENT", "100")
os.environ.setdefault("SAP_USER", "test_user")
os.environ.setdefault("SAP_PASSWORD", "test_pass")
os.environ.setdefault("DB_SERVER", "test-db-server")
os.environ.setdefault("DB_NAME", "test-db")
os.environ.setdefault("DB_USER", "test-db-user")
os.environ.setdefault("DB_PASSWORD", "test-db-pass")

# ── 2. Project root on sys.path ───────────────────────────────────────────
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


# ── 3. Fixtures ────────────────────────────────────────────────────────────
import pytest
from unittest.mock import MagicMock

import db_client


@pytest.fixture
def mock_db():
    """
    Return a DatabaseClient instance with a MagicMock cursor/conn.

    `_detect_date_columns` is mocked to return an empty set so the test
    does not try to introspect SQL Server.
    """
    db = db_client.DatabaseClient.__new__(db_client.DatabaseClient)
    db.cursor = MagicMock()
    db.conn = MagicMock()
    db.conn.commit = MagicMock()
    db.conn.rollback = MagicMock()
    db._current_table = ""
    db._detect_date_columns = MagicMock(return_value=set())
    return db
