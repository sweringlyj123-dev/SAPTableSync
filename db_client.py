"""
db_client.py — SQL Server database client for SAPTableSync.

Provides DatabaseClient class with:
  - connect / close / test
  - table_exists / create_table_from_sap_fields
  - merge_upsert (MERGE INTO)
  - delete_and_insert (REPLACE mode)
  - execute_query (generic SELECT)
  - get_table_list / get_table_columns
"""

import logging
import re
from typing import List, Dict, Any, Optional, Tuple

from config import DB_DEFAULTS, SAP_TYPE_TO_SQL, SQL_BATCH_SIZE

logger = logging.getLogger(__name__)

# ─── SQL identifier / operator validation (C4 defense-in-depth) ───────────────
# Field names and table names embedded in SQL must match this pattern.
# SQL Server standard: letter or underscore start, then letters/digits/underscore,
# up to 64 chars. Case-insensitive on the server, so we accept either case here.
_SQL_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")

# Operators we allow in user-supplied WHERE conditions. Everything else is
# rejected outright to keep the surface tight.
_ALLOWED_OPS = frozenset({"=", "<>", "!=", "<", "<=", ">", ">=", "IN", "NOT IN"})


class DatabaseClient:
    """SQL Server database wrapper for SAPTableSync operations."""

    def __init__(self):
        self.conn = None
        self.cursor = None

    def connect(self, config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Establish pyodbc connection. config overrides DB_DEFAULTS."""
        try:
            import pyodbc
        except ImportError:
            return {"success": False, "message": "pyodbc 未安装"}

        cfg = {**DB_DEFAULTS, **(config or {})}
        try:
            conn_str = (
                f"DRIVER={{{cfg.get('driver', 'SQL Server')}}};"
                f"SERVER={cfg.get('server', '')};"
                f"DATABASE={cfg.get('database', '')};"
                f"UID={cfg.get('uid', '')};"
                f"PWD={cfg.get('pwd', '')};"
            )
            self.conn = pyodbc.connect(conn_str)
            self.cursor = self.conn.cursor()
            return {"success": True, "message": "数据库连接成功"}
        except Exception as e:
            return {"success": False, "message": str(e)}

    def close(self):
        """Close the database connection."""
        if self.cursor:
            try:
                self.cursor.close()
            except Exception:
                pass
            self.cursor = None
        if self.conn:
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = None

    def table_exists(self, table_name: str) -> bool:
        """Check if a table exists in the database."""
        try:
            self.cursor.execute(
                "SELECT OBJECT_ID(?)", (table_name,)
            )
            return self.cursor.fetchone()[0] is not None
        except Exception as e:
            logger.warning(f"table_exists check failed for {table_name}: {e}")
            return False

    def create_table_from_sap_fields(
        self,
        table_name: str,
        sap_fields: List[Dict[str, str]],
    ) -> Dict[str, Any]:
        """
        Create a SQL Server table from SAP field metadata.

        sap_fields: [{"FIELDNAME": "BUKRS", "TYPE": "CHAR", "LENGTH": "4"}, ...]

        Returns {"success": True/False, "message": "..."}
        """
        if not sap_fields:
            return {"success": False, "message": "No field metadata provided"}

        col_defs = []
        for f in sap_fields:
            name = f.get("FIELDNAME", "").strip()
            sap_type = f.get("TYPE", "").strip().upper()
            length = f.get("LENGTH", "50")

            if not name:
                continue

            if sap_type in SAP_TYPE_TO_SQL:
                sql_type = SAP_TYPE_TO_SQL[sap_type].format(length=length)
            else:
                sql_type = f"NVARCHAR({length})"

            col_defs.append(f"[{name}] {sql_type} NULL")

        if not col_defs:
            return {"success": False, "message": "No valid columns to create"}

        sql = f"CREATE TABLE [{table_name}] (\n  " + ",\n  ".join(col_defs) + "\n)"

        try:
            self.cursor.execute(sql)
            self.conn.commit()
            logger.info(f"Created table [{table_name}] with {len(col_defs)} columns")
            return {"success": True, "message": f"表 [{table_name}] 创建成功，{len(col_defs)} 列"}
        except Exception as e:
            logger.error(f"CREATE TABLE [{table_name}] failed: {e}")
            return {"success": False, "message": str(e)}

    # ── MERGE Upsert ─────────────────────────────────────────────────────────────

    def merge_upsert(
        self,
        table_name: str,
        key_fields: List[str],
        all_fields: List[str],
        data: List[Dict[str, Any]],
        batch_size: int = SQL_BATCH_SIZE,
    ) -> Dict[str, Any]:
        """
        MERGE INTO target table using key_fields as the ON condition.
        Non-key fields are updated on match; all fields inserted when no match.

        Returns a C6-honest counter dict — see "Counter semantics" below.

        Counter semantics (C6):
        ----------------------
        A SQL Server MERGE statement affects a row whether it INSERTs or UPDATEs,
        and the per-row branch is not surfaced by pyodbc's rowcount. Counting
        "inserted" and "updated" separately would require OUTPUT $action INTO a
        temp table (extra round trips) or pre-screening keys in Python (extra
        network). We avoid that complexity and just report:
            - "mode"     : "merge"        — always
            - "processed": N              — rows the MERGE attempted to write
            - "inserted" : 0              — see note (we don't compute this in merge mode)
            - "deleted"  : 0              — not applicable in merge mode
            - "updated"  : 0              — REMOVED in C6 (was always a lie anyway)
        The frontend should display "processed" for the row count, and label
        the operation as "merge" so users know inserts-vs-updates are merged.
        """
        if not data:
            return {
                "success": True, "mode": "merge",
                "processed": 0, "inserted": 0, "deleted": 0,
                "message": "No data",
            }

        self._current_table = table_name
        non_key_fields = [f for f in all_fields if f not in key_fields]
        sql = self._build_merge_sql(table_name, key_fields, all_fields, non_key_fields)

        total_processed = 0

        for batch_start in range(0, len(data), batch_size):
            batch = data[batch_start:batch_start + batch_size]
            try:
                self._execute_merge_batch(sql, all_fields, batch, table=table_name)
                total_processed += len(batch)
            except Exception as e:
                self.conn.rollback()
                logger.error(f"MERGE batch failed at offset {batch_start}: {e}")
                return {
                    "success": False, "mode": "merge",
                    "message": str(e),
                    "processed": total_processed,
                    "inserted": 0, "deleted": 0,
                }

        try:
            self.conn.commit()
        except Exception as e:
            logger.error(f"MERGE commit failed: {e}")
            return {"success": False, "mode": "merge", "message": str(e)}

        return {
            "success": True, "mode": "merge",
            "processed": total_processed,
            "inserted": 0,        # C6: honest — we don't track per-row branch
            "deleted": 0,
            "message": f"merge 完成，处理 {total_processed} 行（插入+更新合计）",
        }

    def _build_merge_sql(
        self,
        table_name: str,
        key_fields: List[str],
        all_fields: List[str],
        non_key_fields: List[str],
    ) -> str:
        """Build a parameterized MERGE INTO SQL statement."""
        if not key_fields:
            raise ValueError(
                f"merge 模式必须指定 key_fields（唯一键），"
                f"表 [{table_name}] 的 key_fields 为空。"
                f"请在表配置中设置 key_fields，或改用 replace 模式。"
            )
        bracketed = lambda name: f"[{name}]"

        cols = ", ".join(bracketed(f) for f in all_fields)
        placeholders = ", ".join("?" for _ in all_fields)

        on_clause = " AND ".join(
            f"target.{bracketed(k)} = source.{bracketed(k)}" for k in key_fields
        )

        if non_key_fields:
            update_set = ", ".join(
                f"target.{bracketed(f)} = source.{bracketed(f)}" for f in non_key_fields
            )
        else:
            update_set = f"target.{bracketed(all_fields[0])} = source.{bracketed(all_fields[0])}"

        src_cols = ", ".join(f"source.{bracketed(f)}" for f in all_fields)

        return (
            f"MERGE INTO [{table_name}] AS target "
            f"USING (VALUES ({placeholders})) AS source ({cols}) "
            f"ON {on_clause} "
            f"WHEN MATCHED THEN UPDATE SET {update_set} "
            f"WHEN NOT MATCHED THEN INSERT ({cols}) VALUES ({src_cols});"
        )

    def _detect_date_columns(self, table_name: str) -> set:
        """Query INFORMATION_SCHEMA to find DATE/DATETIME/TIME columns for a table."""
        date_time_types = {
            'date', 'datetime', 'datetime2', 'smalldatetime',
            'datetimeoffset', 'timestamp', 'time'
        }
        try:
            self.cursor.execute(
                "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
                "WHERE TABLE_NAME = ? AND DATA_TYPE IN (" +
                ", ".join(f"'{t}'" for t in date_time_types) + ")",
                (table_name,)
            )
            return {row[0].upper() for row in self.cursor.fetchall()}
        except Exception as e:
            logger.warning(f"_detect_date_columns failed for {table_name}: {e}")
            return set()

    def _is_valid_sap_date(self, s: str) -> bool:
        """Check if string is a valid SAP date (YYYYMMDD, valid year/month/day)."""
        if not isinstance(s, str) or len(s) != 8 or not s.isdigit():
            return False
        try:
            y, m, d = int(s[:4]), int(s[4:6]), int(s[6:8])
            return 1990 <= y <= 2099 and 1 <= m <= 12 and 1 <= d <= 31
        except Exception:
            return False

    def _is_valid_sap_time(self, s: str) -> bool:
        """Check if string is a valid SAP time (HHMMSS, valid hour/minute/second)."""
        if not isinstance(s, str) or len(s) != 6 or not s.isdigit():
            return False
        try:
            h, m, sec = int(s[:2]), int(s[2:4]), int(s[4:6])
            return 0 <= h <= 23 and 0 <= m <= 59 and 0 <= sec <= 59
        except Exception:
            return False

    def _convert_row_dates(
        self,
        values: List,
        all_fields: List[str],
        date_cols: set,
    ) -> List:
        """
        Convert SAP date/time fields to SQL Server formats:
          - DATE columns: YYYYMMDD → YYYY-MM-DD
          - TIME columns: HHMMSS → HH:MM:SS
        Only converts if:
          1. Field is a DATE/DATETIME/TIME column in SQL Server (date_cols)
          2. AND value is a valid SAP date/time string
        Empty strings and '00000000' always become None.
        """
        converted = []
        for i, v in enumerate(values):
            field = all_fields[i] if i < len(all_fields) else ""
            field_upper = field.upper()

            # Empty / null → None
            if v is None or (isinstance(v, str) and v.strip() == ""):
                converted.append(None)
                continue

            v_str = v if isinstance(v, str) else str(v)
            v_stripped = v_str.strip()

            # SAP empty date marker
            if v_stripped == "00000000":
                converted.append(None)
                continue

            # Only convert if field is a DATE/DATETIME/TIME column in SQL Server
            if field_upper in date_cols:
                if self._is_valid_sap_date(v_stripped):
                    # DATE column: YYYYMMDD → YYYY-MM-DD
                    converted_val = f"{v_stripped[:4]}-{v_stripped[4:6]}-{v_stripped[6:8]}"
                    converted.append(converted_val)
                elif self._is_valid_sap_time(v_stripped):
                    # TIME column: HHMMSS → HH:MM:SS
                    converted_val = f"{v_stripped[:2]}:{v_stripped[2:4]}:{v_stripped[4:6]}"
                    converted.append(converted_val)
                else:
                    # Keep original if not a recognized format
                    converted.append(v)
            else:
                # Keep original value
                converted.append(v)

        return converted

    def _execute_merge_batch(
        self,
        sql: str,
        all_fields: List[str],
        batch: List[Dict[str, Any]],
        table: str = "",
    ):
        """Execute a single MERGE batch with parameterized values."""
        date_cols = self._detect_date_columns(table) if table else set()

        for row in batch:
            values = [row.get(f) for f in all_fields]
            values = self._convert_row_dates(values, all_fields, date_cols)
            self.cursor.execute(sql, values)

    # ── REPLACE Mode (DELETE + INSERT) ──────────────────────────────────────────

    def delete_and_insert(
        self,
        table_name: str,
        all_fields: List[str],
        data: List[Dict[str, Any]],
        delete_conditions: Optional[List[Dict[str, Any]]] = None,
        batch_size: int = SQL_BATCH_SIZE,
    ) -> Dict[str, Any]:
        """
        REPLACE mode: DELETE matching rows by `delete_conditions`, then INSERT new data.

        `delete_conditions` is a list of structured, parameterized conditions:
            [
                {"field": "BUKRS", "op": "IN",   "values": ["1000", "2000"]},
                {"field": "GJAHR", "op": ">=",   "values": ["2024"]},
                {"field": "GJAHR", "op": "<=",   "values": ["2026"]},
                ...
            ]
        - `field` must match the SQL identifier regex (letters/digits/_/≤64 chars)
        - `op`   must be in {=, <>, !=, <, <=, >, >=, IN, NOT IN}
        - `values` are bound as `?` parameters — NEVER concatenated into SQL

        Empty / None `delete_conditions` means "delete every row" (preserves the
        pre-C4 semantic of `delete_where = "1=1"`).

        Counter semantics (C6):
        ----------------------
        In REPLACE mode the row counts are unambiguous (DELETE is real, INSERTs
        are real), so we report:
            - "mode"     : "replace"     — always
            - "processed": N              — == inserted (alias for symmetry with merge)
            - "inserted" : N              — actual rows inserted
            - "deleted"  : M              — actual rows deleted
            - "updated"  : not present    — never applicable
        """
        if not data:
            return {
                "success": True, "mode": "replace",
                "processed": 0, "inserted": 0, "deleted": 0,
                "message": "No data",
            }

        _validate_identifier(table_name, "table_name")
        for f in all_fields:
            _validate_identifier(f, "field name")

        self._current_table = table_name
        date_cols = self._detect_date_columns(table_name)

        deleted = 0
        if delete_conditions:
            try:
                where_sql, where_params = _build_where_clause(delete_conditions)
            except ValueError as ve:
                # Bad caller input — do NOT silently swallow. The whole
                # delete_and_insert operation must fail.
                logger.error(f"DELETE conditions invalid for [{table_name}]: {ve}")
                return {
                    "success": False, "mode": "replace",
                    "message": f"Invalid delete conditions: {ve}",
                    "processed": 0, "inserted": 0, "deleted": 0,
                }
            try:
                del_sql = f"DELETE FROM [{table_name}] WHERE {where_sql}"
                self.cursor.execute(del_sql, where_params)
                deleted = self.cursor.rowcount
                self.conn.commit()
                logger.info(
                    f"DELETE from [{table_name}]: {deleted} rows removed "
                    f"(conditions={len(delete_conditions)})"
                )
            except Exception as e:
                # Pre-C4 this only logged a warning and continued, which left the
                # table in a half-state (no DELETE, then INSERT). Now we roll back
                # and abort so the caller can retry with fixed conditions.
                try:
                    self.conn.rollback()
                except Exception:
                    pass
                logger.error(f"DELETE before insert failed (aborting): {e}")
                return {
                    "success": False, "mode": "replace",
                    "message": f"DELETE failed: {e}",
                    "processed": 0, "inserted": 0, "deleted": 0,
                }

        cols = ", ".join(f"[{f}]" for f in all_fields)
        placeholders = ", ".join("?" for _ in all_fields)
        insert_sql = f"INSERT INTO [{table_name}] ({cols}) VALUES ({placeholders})"

        inserted = 0
        for batch_start in range(0, len(data), batch_size):
            batch = data[batch_start:batch_start + batch_size]
            try:
                for row_idx, row in enumerate(batch):
                    values = [row.get(f) for f in all_fields]
                    values = self._convert_row_dates(values, all_fields, date_cols)
                    try:
                        self.cursor.execute(insert_sql, values)
                        inserted += 1
                    except Exception as row_e:
                        logger.error(f"[INSERT-ERROR] row {row_idx}: {row_e}")
                        logger.error(f"[INSERT-ERROR] fields: {all_fields}")
                        logger.error(f"[INSERT-ERROR] values: {values}")
                        raise
                self.conn.commit()
            except Exception as e:
                self.conn.rollback()
                logger.error(f"INSERT batch failed at offset {batch_start}: {e}")
                return {
                    "success": False, "mode": "replace",
                    "message": str(e),
                    "processed": inserted, "inserted": inserted, "deleted": deleted,
                }

        return {
            "success": True, "mode": "replace",
            "processed": inserted,
            "inserted": inserted,
            "deleted": deleted,
            "message": f"删除 {deleted}，插入 {inserted} 行",
        }

    # ── Generic Query ────────────────────────────────────────────────────────────

    def execute_query(
        self,
        table_name: str,
        columns: Optional[List[str]] = None,
        where: Optional[Dict[str, Any]] = None,
        order_by: Optional[str] = None,
        top: int = 2000,
    ) -> Dict[str, Any]:
        """
        Execute a parameterized SELECT query.

        where: {field_name: value} — simple equality filters
        """
        cols = ", ".join(f"[{c}]" for c in columns) if columns else "*"
        sql = f"SELECT TOP {top} {cols} FROM [{table_name}]"

        conditions = []
        params = []
        if where:
            for key, val in where.items():
                if val is None or val == "":
                    continue
                conditions.append(f"[{key}] = ?")
                params.append(val)

        if conditions:
            sql += " WHERE " + " AND ".join(conditions)

        if order_by:
            sql += f" ORDER BY {order_by}"

        try:
            self.cursor.execute(sql, params)
            col_names = [col[0] for col in self.cursor.description]
            rows = self.cursor.fetchall()
            data = [dict(zip(col_names, row)) for row in rows]
            return {"success": True, "data": data, "total": len(data), "columns": col_names}
        except Exception as e:
            logger.error(f"execute_query failed: {e}")
            return {"success": False, "message": str(e), "data": [], "total": 0}

    def get_table_list(self) -> List[str]:
        """Get list of user tables in the database."""
        try:
            self.cursor.execute(
                "SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES "
                "WHERE TABLE_TYPE = 'BASE TABLE' ORDER BY TABLE_NAME"
            )
            return [row[0] for row in self.cursor.fetchall()]
        except Exception as e:
            logger.error(f"get_table_list failed: {e}")
            return []

    def get_table_columns(self, table_name: str) -> List[Dict[str, str]]:
        """Get column metadata for a table."""
        try:
            self.cursor.execute(
                "SELECT COLUMN_NAME, DATA_TYPE, CHARACTER_MAXIMUM_LENGTH "
                "FROM INFORMATION_SCHEMA.COLUMNS "
                "WHERE TABLE_NAME = ? ORDER BY ORDINAL_POSITION",
                (table_name,)
            )
            return [
                {"name": row[0], "type": row[1], "length": row[2]}
                for row in self.cursor.fetchall()
            ]
        except Exception as e:
            logger.error(f"get_table_columns failed for {table_name}: {e}")
            return []

    def ensure_column_widths(
        self,
        table_name: str,
        required_fields: List[str],
        all_rows: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """
        Ensure existing table columns are wide enough for the data.
        If a column is too narrow, ALTER it to accommodate the widest value.

        On success:      {"success": True, "altered": ["COL1", "COL2"]}
        On partial fail: {"success": False, "altered": [...], "failures": [{"column": ..., "error": ..., "from": ..., "to": ...}], "message": "..."}
        """
        try:
            existing_cols = {c["name"].upper(): c for c in self.get_table_columns(table_name)}
            if not existing_cols:
                return {"success": True, "altered": []}

            # Calculate max lengths needed for each field
            max_lens = {}
            for row in all_rows:
                for f in required_fields:
                    v = row.get(f)
                    if isinstance(v, str):
                        max_lens[f] = max(max_lens.get(f, 0), len(v))

            altered: List[str] = []
            failures: List[Dict[str, Any]] = []
            for fname in required_fields:
                fname_upper = fname.upper()
                if fname_upper not in existing_cols:
                    continue
                col = existing_cols[fname_upper]
                current_type = col["type"].upper()
                current_len = col["length"] or 0
                required_len = max_lens.get(fname, 0)

                # Only expand NVARCHAR columns, and only if needed
                if "NVARCHAR" in current_type and required_len > current_len:
                    new_len = min(max(required_len, 1), 4000)
                    if new_len > current_len:
                        alter_sql = f"ALTER TABLE [{table_name}] ALTER COLUMN [{fname}] NVARCHAR({new_len}) NULL"
                        logger.info(f"Attempting to alter column [{table_name}].[{fname}] from NVARCHAR({current_len}) to NVARCHAR({new_len})")
                        try:
                            self.cursor.execute(alter_sql)
                            self.conn.commit()
                            altered.append(fname)
                            logger.info(f"Altered column [{table_name}].[{fname}]: {current_len} -> {new_len}")
                        except Exception as e:
                            logger.error(
                                f"Failed to alter column [{table_name}].[{fname}]: {e} "
                                f"(required NVARCHAR({new_len}), have NVARCHAR({current_len}))"
                            )
                            failures.append({
                                "column": fname,
                                "from": current_len,
                                "to": new_len,
                                "required": required_len,
                                "error": str(e),
                            })
                            # Roll back so the connection is usable for subsequent ALTERs
                            try:
                                self.conn.rollback()
                            except Exception:
                                pass

            if failures:
                return {
                    "success": False,
                    "altered": altered,
                    "failures": failures,
                    "message": (
                        f"ALTER failed for {len(failures)} column(s) on [{table_name}]: "
                        + ", ".join(f["column"] for f in failures)
                    ),
                }
            return {"success": True, "altered": altered}
        except Exception as e:
            logger.error(f"ensure_column_widths failed: {e}")
            return {"success": False, "message": str(e), "failures": [], "altered": []}


# ─── Module-level helpers (C4) ────────────────────────────────────────────────


def _validate_identifier(name: Any, kind: str = "identifier") -> str:
    """
    Raise ValueError if `name` is not a valid SQL Server identifier.

    Defense-in-depth: even though field names in this codebase originate from
    trusted config files, we validate at the SQL boundary so that a future
    bug elsewhere can't slip a `BUKRS]; DROP TABLE x; --` through.
    """
    if not isinstance(name, str) or not _SQL_IDENT_RE.match(name):
        raise ValueError(f"Invalid {kind}: {name!r} (must match {_SQL_IDENT_RE.pattern})")
    return name


def _build_where_clause(conditions: List[Dict[str, Any]]) -> Tuple[str, List[Any]]:
    """
    Convert a list of structured conditions into a parameterized WHERE fragment.

    Returns:
        (sql_fragment, params_list) — both meant to be passed to
        `cursor.execute(sql_fragment, params_list)`.

    The fragment uses `[bracketed]` field names (safe because field names
    passed the identifier regex) and `?` placeholders for values. Values
    are NEVER spliced into the SQL string.
    """
    if not conditions:
        return "1=1", []

    parts: List[str] = []
    params: List[Any] = []

    for idx, cond in enumerate(conditions):
        if not isinstance(cond, dict):
            raise ValueError(f"condition #{idx} is not a dict: {cond!r}")
        field = _validate_identifier(cond.get("field"), f"condition #{idx} field")
        op_raw = cond.get("op")
        if not isinstance(op_raw, str):
            raise ValueError(f"condition #{idx} op must be a string, got {op_raw!r}")
        op = op_raw.strip().upper()
        if op not in _ALLOWED_OPS:
            raise ValueError(
                f"condition #{idx} op {op_raw!r} not in allowed set "
                f"{sorted(_ALLOWED_OPS)}"
            )

        values = cond.get("values", [])
        if not isinstance(values, (list, tuple)):
            values = [values]

        if op in ("IN", "NOT IN"):
            if not values:
                raise ValueError(
                    f"condition #{idx} ({field} {op}) requires non-empty values"
                )
            placeholders = ", ".join("?" for _ in values)
            parts.append(f"[{field}] {op} ({placeholders})")
            params.extend(values)
        else:
            if len(values) != 1:
                raise ValueError(
                    f"condition #{idx} ({field} {op}) requires exactly one value, "
                    f"got {len(values)}"
                )
            parts.append(f"[{field}] {op} ?")
            params.append(values[0])

    return " AND ".join(parts), params
