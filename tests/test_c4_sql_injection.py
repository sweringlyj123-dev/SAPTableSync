"""
Tests for the C4 SQL-injection fix in db_client._build_where_clause and
delete_and_insert.

Background
----------
Pre-C4, `delete_and_insert` accepted `delete_where: str` and the caller
concatenated SAP field values into a f-string SQL like
`WHERE [BUKRS] IN ('1000','2000')`. A SAP-side value containing `'` would
break the SQL; a malicious value could inject arbitrary DDL/DML.

C4 replaced the string with a structured
`delete_conditions: List[{field, op, values}]` and added:
    - `_SQL_IDENT_RE` for table/field name validation
    - `_ALLOWED_OPS` whitelist = {=, <>, !=, <, <=, >, >=, IN, NOT IN}
    - `_build_where_clause()` constructing `?` placeholder SQL

These tests verify that:
    1. Normal IN / range queries work and produce `?` placeholders
    2. Malicious values (apostrophes, UNION, DROP) are bound as parameters
    3. Malicious field names are rejected at the validation boundary
    4. Disallowed operators are rejected
    5. delete_and_insert propagates bad-input failures (no silent swallow)
"""
import pytest

import db_client


# ── _build_where_clause — happy paths ─────────────────────────────────────

class TestBuildWhereClauseHappyPath:
    def test_in_clause_with_three_values(self):
        sql, params = db_client._build_where_clause([
            {"field": "BUKRS", "op": "IN", "values": ["1000", "2000", "3000"]},
        ])
        assert sql == "[BUKRS] IN (?, ?, ?)"
        assert params == ["1000", "2000", "3000"]

    def test_range_with_ge_and_le(self):
        sql, params = db_client._build_where_clause([
            {"field": "GJAHR", "op": ">=", "values": ["2024"]},
            {"field": "GJAHR", "op": "<=", "values": ["2026"]},
        ])
        assert sql == "[GJAHR] >= ? AND [GJAHR] <= ?"
        assert params == ["2024", "2026"]

    def test_equality_single_value(self):
        sql, params = db_client._build_where_clause([
            {"field": "BUKRS", "op": "=", "values": ["1000"]},
        ])
        assert sql == "[BUKRS] = ?"
        assert params == ["1000"]

    def test_not_in_clause(self):
        sql, params = db_client._build_where_clause([
            {"field": "BUKRS", "op": "NOT IN", "values": ["9999"]},
        ])
        assert sql == "[BUKRS] NOT IN (?)"
        assert params == ["9999"]

    def test_not_equal_with_bang(self):
        """`!=` and `<>` are both accepted."""
        sql, params = db_client._build_where_clause([
            {"field": "BUKRS", "op": "!=", "values": ["1000"]},
        ])
        assert sql == "[BUKRS] != ?"
        assert params == ["1000"]

    def test_empty_conditions_yields_1_eq_1(self):
        """Pre-C4 `delete_where = "1=1"` was the "delete all" sentinel;
        an empty conditions list must produce the same SQL."""
        sql, params = db_client._build_where_clause([])
        assert sql == "1=1"
        assert params == []


# ── _build_where_clause — value injection attempts ────────────────────────

class TestValueInjectionAttempts:
    def test_apostrophe_or_drop_becomes_a_parameter(self):
        """The classic SQL injection payload: apostrophe + OR + DROP."""
        malicious = "1' OR '1'='1'; DROP TABLE SAP_BSEG; --"
        sql, params = db_client._build_where_clause([
            {"field": "BUKRS", "op": "=", "values": [malicious]},
        ])
        assert sql == "[BUKRS] = ?"
        # Critical: the entire string is bound as a single parameter
        assert params[0] == malicious
        # Critical: the SQL string must NOT contain DROP TABLE
        assert "DROP TABLE" not in sql
        assert "DROP" not in sql
        assert "--" not in sql

    def test_union_select_becomes_a_parameter(self):
        malicious = "1' UNION SELECT password FROM users --"
        sql, params = db_client._build_where_clause([
            {"field": "BUKRS", "op": "=", "values": [malicious]},
        ])
        assert "UNION" not in sql
        assert params[0] == malicious

    def test_in_clause_with_one_malicious_value(self):
        """Even inside an IN (?, ?, ?), the malicious value is a parameter."""
        sql, params = db_client._build_where_clause([
            {"field": "BUKRS", "op": "IN",
             "values": ["1000", "evil'; DROP TABLE x; --", "3000"]},
        ])
        assert sql == "[BUKRS] IN (?, ?, ?)"
        assert params[1] == "evil'; DROP TABLE x; --"
        assert "DROP" not in sql


# ── _validate_identifier — field/table name validation ───────────────────

class TestValidateIdentifier:
    @pytest.mark.parametrize("name", [
        "BUKRS", "GJAHR_2024", "F1", "x", "_underscored", "ABC123",
        "a" * 64,  # max length
    ])
    def test_valid_identifiers_accepted(self, name):
        # Should not raise
        db_client._validate_identifier(name, "field name")

    @pytest.mark.parametrize("name", [
        "BUKRS]; DROP TABLE x; --",  # bracket + semicolon injection
        "1BUKRS",                       # starts with digit
        "BUK RS",                       # contains space
        "BUKRS'; --",                   # contains apostrophe
        "BUKRS--",                      # SQL comment
        "",                             # empty
        "a" * 65,                       # 65 chars, over the 64 limit
        "BÜKRS",                        # non-ASCII
    ])
    def test_invalid_identifiers_rejected(self, name):
        with pytest.raises(ValueError, match=r"Invalid (field name|table name)"):
            db_client._validate_identifier(name, "field name")


# ── _ALLOWED_OPS — operator whitelist ─────────────────────────────────────

class TestAllowedOps:
    @pytest.mark.parametrize("op", ["=", "<>", "!=", "<", "<=", ">", ">=", "IN", "NOT IN"])
    def test_allowed_ops_accepted(self, op):
        sql, params = db_client._build_where_clause([
            {"field": "BUKRS", "op": op, "values": ["1"]},
        ])
        assert sql  # just verify no exception

    @pytest.mark.parametrize("op", ["UNION", "SELECT", "LIKE", "BETWEEN", "IS NULL", "DROP", "1=1"])
    def test_disallowed_ops_rejected(self, op):
        with pytest.raises(ValueError, match=r"op .* not in allowed set"):
            db_client._build_where_clause([
                {"field": "BUKRS", "op": op, "values": ["1"]},
            ])


# ── delete_and_insert — input validation propagation ─────────────────────

class TestDeleteAndInsertInputValidation:
    def test_invalid_conditions_fails_cleanly(self, mock_db):
        """C4 fix: bad caller input must NOT be silently swallowed."""
        result = mock_db.delete_and_insert(
            "SAP_BSEG", ["BUKRS"],
            [{"BUKRS": "1"}],
            delete_conditions=[{"field": "BUKRS", "op": "UNION", "values": ["1"]}],
        )
        assert result["success"] is False
        assert "Invalid" in result["message"]
        # No INSERT should have been issued
        assert not any("INSERT INTO" in str(c) for c in mock_db.cursor.execute.call_args_list)

    def test_invalid_field_name_in_conditions_fails_cleanly(self, mock_db):
        result = mock_db.delete_and_insert(
            "SAP_BSEG", ["BUKRS"],
            [{"BUKRS": "1"}],
            delete_conditions=[{"field": "BUKRS]; DROP TABLE x; --", "op": "=", "values": ["1"]}],
        )
        assert result["success"] is False
        # Cursor must not have been called at all
        assert not mock_db.cursor.execute.called

    def test_invalid_table_name_raises(self, mock_db):
        """Invalid table names raise ValueError at the validation boundary
        (they don't reach the cursor). The exception propagates so callers
        fail fast on misconfiguration."""
        with pytest.raises(ValueError, match=r"Invalid table_name"):
            mock_db.delete_and_insert(
                "SAP_BSEG]; DROP TABLE x; --", ["BUKRS"],
                [{"BUKRS": "1"}],
                delete_conditions=None,
            )
        # Cursor must not have been called
        assert not mock_db.cursor.execute.called

    def test_invalid_field_name_in_all_fields_raises(self, mock_db):
        with pytest.raises(ValueError, match=r"Invalid field name"):
            mock_db.delete_and_insert(
                "SAP_BSEG", ["BUKRS", "BAD'; --"],
                [{"BUKRS": "1", "BAD'; --": "x"}],
                delete_conditions=None,
            )
        assert not mock_db.cursor.execute.called
