"""
sap_client.py — RFC_READ_TABLE encapsulation for SAPTableSync.

Provides:
  - build_options_from_template()  — template-based WHERE clause builder
  - call_sap_read_table()          — single RFC_READ_TABLE call
  - call_sap_read_table_all()      — paginated full read
  - get_sap_table_fields()         — fetch field metadata
"""

import re
import logging
from typing import List, Dict, Any, Optional, Union

from config import DEFAULT_ROWCOUNT

logger = logging.getLogger(__name__)


# ─── WHERE Clause Builder ──────────────────────────────────────────────────────

def build_options_from_template(
    where_template: str,
    params: Dict[str, str]
) -> List[Dict[str, str]]:
    """
    Replace {placeholders} in a WHERE template with runtime values,
    then split into RFC_READ_TABLE OPTIONS (max 72 chars per TEXT line).

    AND / OR keywords inside single-quoted strings are protected from splitting.

    Example:
        template = "BUKRS = '{bukrs}' AND BLDAT >= '{date_from}' AND BLDAT <= '{date_to}'"
        params   = {"bukrs": "9110", "date_from": "20250101", "date_to": "20250131"}

        Returns:
        [{"TEXT": "BUKRS = '9110'"},
         {"TEXT": "AND BLDAT >= '20250101'"},
         {"TEXT": "AND BLDAT <= '20250131'"}]
    """
    # 1. Replace placeholders
    where_str = where_template
    for key, val in params.items():
        where_str = where_str.replace(f"{{{key}}}", val)

    # 1b. Normalize operators: ensure spaces around =, <, >, etc.
    # Without spaces, SAP's Open SQL parser may misinterpret field=value as an identifier
    where_str = re.sub(r'([A-Za-z0-9_])(>=|<=|<>|EQ|NE|LT|GT|LE|GE|=|<|>)', r'\1 \2', where_str)
    where_str = re.sub(r'(>=|<=|<>|EQ|NE|LT|GT|LE|GE|=|<|>)([\'A-Za-z0-9])', r'\1 \2', where_str)
    # Fix double spaces
    where_str = re.sub(r'  +', ' ', where_str)

    # 2. Protect quoted content from split — replace '...' with sentinel
    protected: List[str] = []
    def _protect(m: re.Match) -> str:
        idx = len(protected)
        protected.append(m.group(0))
        return f"\x00{idx}\x00"

    where_str = re.sub(r"'[^']*'", _protect, where_str)

    # 3. Split on AND / OR boundaries (case-insensitive, word-boundary aware)
    tokens = re.split(r'\s+(AND|OR)\s+', where_str, flags=re.IGNORECASE)
    # tokens alternates: clause, AND/OR, clause, AND/OR, ...

    options: List[Dict[str, str]] = []
    current_prefix = ""

    for i, token in enumerate(tokens):
        token = token.strip()
        if not token:
            continue
        if token.upper() in ("AND", "OR"):
            current_prefix = token.upper() + " "
            continue
        # Restore protected quoted content
        def _restore(m: re.Match) -> str:
            idx = int(m.group(1))
            return protected[idx] if idx < len(protected) else m.group(0)
        token = re.sub(r'\x00(\d+)\x00', _restore, token)

        if current_prefix and not token.upper().startswith(("AND ", "OR ")):
            token = current_prefix + token

        options.append({"TEXT": token})
        current_prefix = "AND "

    # 4. Warn on >72 char lines
    for opt in options:
        if len(opt["TEXT"]) > 72:
            logger.warning(
                f"OPTIONS TEXT exceeds 72 chars ({len(opt['TEXT'])} chars): "
                f"{opt['TEXT'][:60]}..."
            )

    return options


def build_options_for_multi_bukrs(
    bukrs_input: str,
    where_template: str,
    params: Dict[str, str]
) -> List[Dict[str, str]]:
    """
    Handle multi-company-code input.
    If bukrs_input contains commas, expand into (BUKRS='x' OR BUKRS='y') form.
    """
    bukrs_list = [b.strip() for b in bukrs_input.split(",") if b.strip()]
    if not bukrs_list:
        return build_options_from_template(where_template, params)

    if len(bukrs_list) == 1:
        params["bukrs"] = bukrs_list[0]
        return build_options_from_template(where_template, params)

    # Multi-BUKRS: generate IN-like expansion
    in_clause = " OR ".join(f"BUKRS = '{b}'" for b in bukrs_list)
    # Create a modified template: replace {bukrs} with the expansion
    modified_template = where_template.replace("{bukrs}", f"__BUKRS_IN__{{bukrs}}__")
    # Now build options with the single placeholder
    params_copy = dict(params)
    params_copy["bukrs"] = ""
    options = build_options_from_template(modified_template, params_copy)
    # Replace the sentinel with the actual IN expansion
    options = [
        {"TEXT": opt["TEXT"].replace("__BUKRS_IN__", f"( {in_clause} )")}
        for opt in options
    ]
    return options


# ─── RFC_READ_TABLE Call ──────────────────────────────────────────────────────

def call_sap_read_table_smart(
    conn,
    sap_table: str,
    fields: List[str],
    options: Optional[List[Dict[str, str]]] = None,
    rowcount: int = DEFAULT_ROWCOUNT,
    rowskips: int = 0,
    delimiter: str = "|",
) -> Dict[str, Any]:
    """
    Proactively split fields to avoid DATA_BUFFER_EXCEEDED.

    Uses SAP field metadata (lengths) to compute the actual WA width,
    then splits fields into chunks that fit under 480 bytes before calling.
    Falls back to the reactive retry in call_sap_read_table if needed.
    """
    # Get field metadata to compute actual lengths
    meta = get_sap_table_fields(conn, sap_table)
    field_lengths: Dict[str, int] = {}
    if meta["success"]:
        for f in meta["fields"]:
            name = f["FIELDNAME"]
            try:
                field_lengths[name] = int(f["LENGTH"])
            except (ValueError, TypeError):
                field_lengths[name] = 20  # conservative default

    # If no fields specified, use all discovered fields
    if not fields:
        fields = [f["FIELDNAME"] for f in meta["fields"]] if meta["success"] else []
    if not fields:
        return {"success": False, "error": "No fields available", "fields": [], "data": [], "total": 0, "has_more": False}

    # Set field lengths for fields not in metadata
    for f in fields:
        if f not in field_lengths:
            field_lengths[f] = 20

    # Extract fields referenced in WHERE clause — must be in every chunk
    # RFC_READ_TABLE requires all WHERE-referenced fields to be in FIELDS
    where_fields: List[str] = []
    if options:
        where_text = " ".join(o.get("TEXT", "") for o in options)
        import re as _re
        SQL_KW = {"AND", "OR", "NOT", "WHERE", "LIKE", "IN", "BETWEEN", "IS", "NULL", "AS"}
        raw_matches = _re.findall(r'\b([A-Z][A-Z0-9_]{1,9})\b', where_text)
        where_fields = [m for m in raw_matches if m not in SQL_KW]
        where_fields = list(dict.fromkeys(where_fields))
        if where_fields:
            logger.info(f"WHERE fields that must be in every chunk: {where_fields}")

    # Ensure WHERE fields are always included in the field list
    fields_with_where = list(where_fields)
    for f in fields:
        if f not in set(where_fields):
            fields_with_where.append(f)

    total_width = estimate_wa_width(fields_with_where, field_lengths)

    if total_width <= 480:
        return call_sap_read_table(
            conn, sap_table, fields_with_where, options, rowcount, rowskips, delimiter
        )

    # Split fields into chunks that each fit under 480 bytes
    # WHERE fields are included in every chunk to avoid SAPSQL_INVALID_FIELDNAME
    chunks: List[List[str]] = []
    current: List[str] = list(where_fields)
    current_w = sum(field_lengths.get(f, 20) + 1 for f in where_fields)
    for f in fields:
        if f in set(where_fields):
            continue  # already added at chunk start
        fw = field_lengths.get(f, 20) + 1
        if current and current_w + fw > 480:
            chunks.append(current)
            current = list(where_fields)
            current_w = sum(field_lengths.get(f, 20) + 1 for f in where_fields)
        current.append(f)
        current_w += fw
    if current:
        chunks.append(current)

    logger.info(
        f"Proactive split: {len(fields)} fields (WA={total_width} bytes) "
        f"→ {len(chunks)} chunks: {[len(c) for c in chunks]}"
    )

    # Read each chunk and merge by row index
    all_data: List[Dict[str, Any]] = []
    all_fields_res: List[str] = []
    total = 0
    has_more = False

    for i, chunk in enumerate(chunks):
        res = call_sap_read_table(
            conn, sap_table, chunk, options, rowcount, rowskips, delimiter
        )
        if not res["success"]:
            return res

        all_fields_res.extend(res["fields"])

        if i == 0:
            all_data = res["data"]
            total = res["total"]
            has_more = res.get("has_more", False)
        else:
            for j, row in enumerate(res["data"]):
                if j < len(all_data):
                    all_data[j].update(row)

    return {
        "success": True,
        "fields": list(dict.fromkeys(all_fields_res)),
        "data": all_data,
        "total": total,
        "has_more": has_more,
    }


def call_sap_read_table(
    conn,
    sap_table: str,
    fields: Optional[List[str]] = None,
    options: Optional[List[Dict[str, str]]] = None,
    rowcount: int = DEFAULT_ROWCOUNT,
    rowskips: int = 0,
    delimiter: str = "|",
) -> Dict[str, Any]:
    """
    Call RFC_READ_TABLE on a SAP system and return parsed data.

    Args:
        conn:        pyrfc.Connection
        sap_table:   SAP table name, e.g. "BSEG"
        fields:      list of field names, or None for all fields
        options:     WHERE conditions, list of {"TEXT": "..."}
        rowcount:    max rows to return
        rowskips:    rows to skip (for pagination)
        delimiter:   field separator in WA string

    Returns:
        {"success": True,
         "fields":  ["BUKRS", "BELNR", ...],
         "data":    [{"BUKRS": "9110", ...}, ...],
         "total":   1500,
         "has_more": False}
    """
    return _call_sap_read_table_inner(
        conn, sap_table, fields, options, rowcount, rowskips, delimiter
    )


def _call_sap_read_table_inner(
    conn,
    sap_table: str,
    fields: Optional[List[str]],
    options: Optional[List[Dict[str, str]]],
    rowcount: int,
    rowskips: int,
    delimiter: str,
) -> Dict[str, Any]:
    """Core RFC_READ_TABLE call. Auto-splits fields on DATA_BUFFER_EXCEEDED."""

    fields_param: Union[List[Dict[str, str]], str] = ""
    if fields:
        fields_param = [{"FIELDNAME": f} for f in fields]

    options_param = options or []

    try:
        result = conn.call(
            "RFC_READ_TABLE",
            QUERY_TABLE=sap_table,
            DELIMITER=delimiter,
            FIELDS=fields_param,
            OPTIONS=options_param,
            ROWCOUNT=rowcount,
            ROWSKIPS=rowskips,
        )
    except Exception as e:
        err_msg = str(e)
        err_code = getattr(e, "code", None)

        # Auto-split on DATA_BUFFER_EXCEEDED
        if "DATA_BUFFER_EXCEEDED" in err_msg:
            # If no fields specified (requesting all), discover them first
            if not fields:
                logger.warning(
                    "DATA_BUFFER_EXCEEDED with no fields specified, "
                    "discovering field list first"
                )
                meta = get_sap_table_fields(conn, sap_table)
                if meta["success"] and meta["fields"]:
                    raw = [f["FIELDNAME"] for f in meta["fields"]]
                    # Filter out DDIC structural elements not directly queryable
                    fields = [
                        f for f in raw
                        if not f.startswith(".") and f.isalnum()
                    ]
                    if len(fields) <= 1:
                        logger.error(
                            f"DATA_BUFFER_EXCEEDED with single field "
                            f"'{fields[0] if fields else '?'}' — cannot split further"
                        )
                        return {
                            "success": False,
                            "error": err_msg,
                            "error_code": err_code,
                            "fields": [],
                            "data": [],
                            "total": 0,
                            "has_more": False,
                        }
                else:
                    logger.error(f"Cannot discover fields to split: {meta.get('error')}")

            if len(fields) > 1:
                mid = len(fields) // 2
                logger.warning(
                    f"DATA_BUFFER_EXCEEDED with {len(fields)} fields, "
                    f"splitting into {mid} + {len(fields) - mid}"
                )
                result_a = _call_sap_read_table_inner(
                    conn, sap_table, fields[:mid], options,
                    rowcount, rowskips, delimiter
                )
                result_b = _call_sap_read_table_inner(
                    conn, sap_table, fields[mid:], options,
                    rowcount, rowskips, delimiter
                )

                if not result_a["success"]:
                    return result_a
                if not result_b["success"]:
                    return result_b

                merged = list(result_a["data"])
                for i, row in enumerate(result_b["data"]):
                    if i < len(merged):
                        merged[i].update(row)
                    else:
                        merged.append(row)

                return {
                    "success": True,
                    "fields": list(dict.fromkeys(result_a["fields"] + result_b["fields"])),
                    "data": merged,
                    "total": max(result_a["total"], result_b["total"]),
                    "has_more": (
                        result_a.get("has_more", False)
                        or result_b.get("has_more", False)
                    ),
                }

            # len(fields) == 1 but still overflow: can't split further

        logger.error(f"RFC_READ_TABLE call failed: {e}")
        return {
            "success": False,
            "error": err_msg,
            "error_code": err_code,
            "fields": [],
            "data": [],
            "total": 0,
            "has_more": False,
        }

    # Parse output FIELDS table (metadata)
    output_fields: List[str] = []
    if "FIELDS" in result:
        output_fields = [f["FIELDNAME"] for f in result["FIELDS"]]

    # Parse output DATA table
    data: List[Dict[str, Any]] = []
    for row in result.get("DATA", []):
        wa = row.get("WA", "")
        if not wa:
            continue
        # Use maxsplit to preserve empty trailing fields
        n = len(output_fields)
        raw_values = wa.split(delimiter, maxsplit=n - 1) if n > 1 else [wa]
        values = [v.strip() for v in raw_values]
        # If we got fewer values than fields, pad with empty strings
        while len(values) < n:
            values.append("")
        if len(values) == n:
            data.append(dict(zip(output_fields, values)))
        else:
            logger.warning(
                f"WA value count mismatch: got {len(values)}, "
                f"expected {n}. WA[:80]={wa[:80]!r}"
            )

    total = len(data)
    has_more = (total == rowcount) and total > 0

    return {
        "success": True,
        "fields": output_fields,
        "data": data,
        "total": total,
        "has_more": has_more,
    }


def call_sap_read_table_all(
    conn,
    sap_table: str,
    fields: Optional[List[str]] = None,
    options: Optional[List[Dict[str, str]]] = None,
    max_total: int = 50000,
    batch_size: int = DEFAULT_ROWCOUNT,
) -> Dict[str, Any]:
    """
    Paginated full read using RFC_READ_TABLE.
    Loops with incrementing ROWSKIPS until no more data or max_total reached.
    """
    all_data: List[Dict[str, Any]] = []
    output_fields: List[str] = []
    offset = 0

    # First call: use smart split to handle field overflow
    is_first = True
    while len(all_data) < max_total:
        caller = call_sap_read_table_smart if is_first else call_sap_read_table
        result = caller(
            conn,
            sap_table=sap_table,
            fields=fields,
            options=options,
            rowcount=batch_size,
            rowskips=offset,
        )
        is_first = False

        if not result["success"]:
            return result  # propagate error

        if not output_fields and result["fields"]:
            output_fields = result["fields"]

        batch = result["data"]
        all_data.extend(batch)
        offset += len(batch)

        if not result["has_more"] or len(batch) == 0:
            break

        logger.info(f"Paginated read: {len(all_data)} rows so far (offset={offset})")

    return {
        "success": True,
        "fields": output_fields or (fields or []),
        "data": all_data,
        "total": len(all_data),
        "has_more": len(all_data) >= max_total,
    }


def get_sap_table_fields(
    conn,
    sap_table: str,
) -> Dict[str, Any]:
    """
    Get field metadata for a SAP table using NO_DATA='X' mode.
    Returns column names, types, and lengths.

    Returns:
        {"success": True,
         "fields": [{"FIELDNAME": "BUKRS", "TYPE": "CHAR", "LENGTH": "4"}, ...]}
    """
    try:
        result = conn.call(
            "RFC_READ_TABLE",
            QUERY_TABLE=sap_table,
            DELIMITER="|",
            NO_DATA="X",
            ROWCOUNT=0,
        )
    except Exception as e:
        logger.error(f"get_sap_table_fields failed for {sap_table}: {e}")
        return {"success": False, "error": str(e), "fields": []}

    fields_meta = []
    if "FIELDS" in result:
        for f in result["FIELDS"]:
            name = f.get("FIELDNAME", "").strip()
            # Skip DDIC structural elements (.INCLUDE, .APPEND etc.)
            if not name or name.startswith("."):
                continue
            fields_meta.append({
                "FIELDNAME": name,
                "TYPE": f.get("TYPE", ""),
                "LENGTH": f.get("LENGTH", ""),
            })

    return {"success": True, "fields": fields_meta}


def estimate_wa_width(fields: List[str], field_lengths: Dict[str, int] = None) -> int:
    """
    Estimate the WA string width for a given field list.
    Each field value = actual chars + 1 delimiter byte.
    Default estimate: 20 chars per field if lengths unknown.
    Returns estimated bytes.
    """
    if not fields:
        return 0
    total = 0
    for f in fields:
        if field_lengths and f in field_lengths:
            total += field_lengths[f] + 1
        else:
            total += 20 + 1  # conservative default
    return total
