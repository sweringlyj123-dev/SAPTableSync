"""
SAPTableSync — default configuration constants.
Environment variables override inline defaults.
"""
import os
from dotenv import load_dotenv

load_dotenv()

SAP_DEFAULTS = {
    "ashost": os.getenv("SAP_APP_SERVER", "192.168.10.9"),
    "sysnr": os.getenv("SAP_SYSTEM_NUMBER", "02"),
    "client": os.getenv("SAP_CLIENT", "200"),
    "user": os.getenv("SAP_USER", "HT035"),
    "passwd": os.getenv("SAP_PASSWORD", "HD123456"),
    "lang": os.getenv("SAP_LANGUAGE", "ZH"),
    "codepage": "8400",
}

DB_DEFAULTS = {
    "driver": "SQL Server",
    "server": os.getenv("DB_SERVER", "192.168.101.18"),
    "database": os.getenv("DB_NAME", "Toubiao"),
    "uid": os.getenv("DB_USER", "huatech"),
    "pwd": os.getenv("DB_PASSWORD", "huadian123"),
}

# SAP data type → SQL Server column type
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
