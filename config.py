"""
SAPTableSync — default configuration constants.
All sensitive values (passwords) must be supplied via environment variables
loaded from a .env file. This module will WARN (but not fail) at import time
if required secrets are missing, so the server can start but SAP/DB
operations will fail until credentials are provided.

Create a .env file in the project root (use .env.example as template).
DO NOT commit your .env file — it is included in .gitignore.
"""
import os
import logging
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

# ─── SAP defaults ─────────────────────────────────────────────────────────────
# Connection coordinates (host, sysnr, client, user, lang) are non-sensitive
# configuration and may remain as empty defaults for the user to fill in.
# Passwords MUST come from environment variables — no hardcoded fallback.
SAP_DEFAULTS = {
    "ashost":   os.getenv("SAP_APP_SERVER", ""),
    "sysnr":    os.getenv("SAP_SYSTEM_NUMBER", ""),
    "client":   os.getenv("SAP_CLIENT", ""),
    "user":     os.getenv("SAP_USER", ""),
    "passwd":   os.getenv("SAP_PASSWORD", ""),       # required, no default
    "lang":     os.getenv("SAP_LANGUAGE", "ZH"),
    "codepage": "8400",                               # SAP standard, not a secret
}

DB_DEFAULTS = {
    "driver":   os.getenv("DB_DRIVER", "SQL Server"),
    "server":   os.getenv("DB_SERVER", ""),
    "database": os.getenv("DB_NAME", ""),
    "uid":      os.getenv("DB_USER", ""),
    "pwd":      os.getenv("DB_PASSWORD", ""),         # required, no default
}

# ─── Secret validation ────────────────────────────────────────────────────────

_REQUIRED_SECRETS = {
    "SAP_PASSWORD": "SAP user password",
    "DB_PASSWORD":  "SQL Server password",
}


def warn_if_secrets_missing() -> None:
    """
    Emit a one-time warning at import if any required secret env var is unset.
    Does NOT raise — the application should still start so the user can
    open the UI and configure credentials through the settings page.
    """
    missing = [name for name in _REQUIRED_SECRETS if not os.getenv(name)]
    if missing:
        logger.warning(
            "Missing required environment variables: %s. "
            "Create a .env file (see .env.example) before running "
            "SAP or DB operations.",
            ", ".join(missing),
        )


warn_if_secrets_missing()

# ─── SAP data type → SQL Server column type ───────────────────────────────────
# (non-sensitive structural mapping, unchanged)

SAP_TYPE_TO_SQL = {
    # Data element types
    "CHAR": "NVARCHAR({length})",
    "NUMC": "NVARCHAR({length})",
    "DATS": "DATE",
    "TIMS": "TIME",
    "DEC": "DECIMAL(18,2)",
    "CURR": "DECIMAL(18,2)",
    "QUAN": "DECIMAL(18,2)",
    "INT4": "INT",
    "INT2": "SMALLINT",
    "INT1": "TINYINT",
    "FLTP": "FLOAT",
    "RAW": "NVARCHAR(max)",
    "LANG": "NVARCHAR(2)",
    "CLNT": "NVARCHAR(3)",
    "UNIT": "NVARCHAR(3)",
    "CUKY": "NVARCHAR(5)",
    # ABAP Dictionary internal types (RFC_READ_TABLE FIELDS output)
    "C": "NVARCHAR({length})",
    "N": "NVARCHAR({length})",
    "D": "DATE",
    "I": "INT",
    "P": "DECIMAL(18,2)",
    "F": "FLOAT",
    "T": "TIME",
    "X": "VARBINARY({length})",
}

# RFC_READ_TABLE row width limit (bytes)
MAX_WA_WIDTH = 512

# Maximum rows per single RFC_READ_TABLE call
DEFAULT_ROWCOUNT = 5000

# Maximum total rows across all pages
MAX_TOTAL_ROWS = 50000

# SQL batch size for MERGE / INSERT
SQL_BATCH_SIZE = 500

# SAP connection retry settings
SAP_RETRY_DELAYS = [10, 20, 30]  # seconds
SAP_RETRY_MAX = 3
