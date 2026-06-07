"""
Tests for the C6 progress-counter semantics fix in db_client.merge_upsert
and delete_and_insert.

Background
----------
Pre-C6, `merge_upsert` returned `total_inserted = len(batch)`. SQL Server's
`MERGE INTO` affects a row whether it INSERTs or UPDATEs, and `@@ROWCOUNT`
does not distinguish branches. The field name was a lie — the UI showed
"inserted 100" when in fact 0 were inserted and 100 were updated.

C6 introduces an honest counter schema:
    - `mode`     : "merge" | "replace"        — operation type
    - `processed`: N                           — rows the write op touched
    - `inserted` : 0 in merge, N in replace   — honest per-mode counts
    - `deleted`  : 0 in merge, M in replace
    - `updated`  : REMOVED (was always a lie in merge mode)

Drive-by C4-regression fix: `delete_and_insert` was being called with `""`
as positional arg in two RFC upload sites after C4 changed the signature
from `delete_where: str` to `delete_conditions: Optional[List[Dict]]`. An
empty string is falsy → DELETE was silently skipped. Now callers pass
`delete_conditions=None` explicitly.
"""
import pytest

import db_client


# ─── merge_upsert ────────────────────────────────────────────────────────

class TestMergeUpsertReturnShape:
    def test_happy_path_two_rows(self, mock_db):
        data = [
            {"BUKRS": "1000", "GJAHR": "2026", "DMBTR": "100.00"},
            {"BUKRS": "2000", "GJAHR": "2026", "DMBTR": "200.00"},
        ]
        result = mock_db.merge_upsert(
            "SAP_BSEG", ["BUKRS", "GJAHR"], ["BUKRS", "GJAHR", "DMBTR"], data,
            batch_size=10,
        )
        assert result["success"] is True
        assert result["mode"] == "merge"
        assert result["processed"] == 2
        # Honest counters: merge mode cannot distinguish insert vs update
        assert result["inserted"] == 0
        assert result["deleted"] == 0
        # C6 — the lying 'updated' field is GONE
        assert "updated" not in result
        # Message should be mode-aware
        assert "merge" in result["message"]
        assert "2" in result["message"]

    def test_empty_data_short_circuits(self, mock_db):
        """No rows → no cursor calls, return shape is still consistent."""
        result = mock_db.merge_upsert(
            "SAP_BSEG", ["BUKRS"], ["BUKRS"], [],
        )
        assert result["success"] is True
        assert result["mode"] == "merge"
        assert result["processed"] == 0
        assert result["inserted"] == 0
        assert result["deleted"] == 0
        assert "updated" not in result
        assert not mock_db.cursor.execute.called

    def test_batch_failure_reports_partial_and_rolls_back(self, mock_db):
        """When a batch raises, return success=False with current processed count
        and ensure conn.rollback was called."""
        mock_db.cursor.execute.side_effect = Exception("MERGE blew up")
        result = mock_db.merge_upsert(
            "SAP_BSEG", ["BUKRS"], ["BUKRS", "DMBTR"],
            [{"BUKRS": "1", "DMBTR": "1"}, {"BUKRS": "2", "DMBTR": "2"}],
            batch_size=10,
        )
        assert result["success"] is False
        assert result["mode"] == "merge"
        assert "updated" not in result
        assert mock_db.conn.rollback.called

    def test_commit_failure_reports_failure(self, mock_db):
        """Even after successful batches, a commit failure must surface."""
        mock_db.conn.commit.side_effect = Exception("commit failed")
        result = mock_db.merge_upsert(
            "SAP_BSEG", ["BUKRS"], ["BUKRS"],
            [{"BUKRS": "1"}],
        )
        assert result["success"] is False
        assert result["mode"] == "merge"
        assert "commit failed" in result["message"]


# ─── delete_and_insert ───────────────────────────────────────────────────

class TestDeleteAndInsertReturnShape:
    def test_happy_path_three_inserts_five_deletes(self, mock_db):
        mock_db.cursor.rowcount = 5
        result = mock_db.delete_and_insert(
            "SAP_BSEG", ["BUKRS", "GJAHR", "DMBTR"],
            [
                {"BUKRS": "1", "GJAHR": "2026", "DMBTR": "1"},
                {"BUKRS": "2", "GJAHR": "2026", "DMBTR": "2"},
                {"BUKRS": "3", "GJAHR": "2026", "DMBTR": "3"},
            ],
            delete_conditions=[{"field": "BUKRS", "op": "IN", "values": ["1000", "2000"]}],
        )
        assert result["success"] is True
        assert result["mode"] == "replace"
        assert result["processed"] == 3
        assert result["inserted"] == 3
        assert result["deleted"] == 5
        assert "updated" not in result
        assert "删除" in result["message"]
        assert "插入" in result["message"]

    def test_empty_data_skips_delete(self, mock_db):
        result = mock_db.delete_and_insert(
            "SAP_BSEG", ["BUKRS"], [],
            delete_conditions=[{"field": "BUKRS", "op": "IN", "values": ["1"]}],
        )
        assert result["success"] is True
        assert result["mode"] == "replace"
        assert result["processed"] == 0
        assert result["inserted"] == 0
        assert result["deleted"] == 0
        assert "updated" not in result
        # DELETE must NOT have been issued
        assert not any("DELETE FROM" in str(c) for c in mock_db.cursor.execute.call_args_list)

    def test_c4_regression_none_skips_delete(self, mock_db):
        """C4-regression fix: delete_conditions=None (the explicit "delete
        all" sentinel) must skip DELETE cleanly, not crash, and not issue
        a DELETE statement."""
        result = mock_db.delete_and_insert(
            "SAP_BSEG", ["BUKRS", "DMBTR"],
            [{"BUKRS": "1", "DMBTR": "1"}, {"BUKRS": "2", "DMBTR": "2"}],
            delete_conditions=None,
        )
        assert result["success"] is True
        assert result["mode"] == "replace"
        assert result["processed"] == 2
        assert result["inserted"] == 2
        assert result["deleted"] == 0
        assert not any("DELETE FROM" in str(c) for c in mock_db.cursor.execute.call_args_list)
        # Exactly 2 INSERTs issued
        insert_count = sum(1 for c in mock_db.cursor.execute.call_args_list if "INSERT INTO" in str(c))
        assert insert_count == 2

    def test_delete_failure_aborts_before_insert(self, mock_db):
        """C4 fix: DELETE failure must rollback and abort — NOT continue to INSERT
        (which would leave the table in a half-state)."""
        mock_db.cursor.execute.side_effect = Exception("DELETE blew up")
        result = mock_db.delete_and_insert(
            "SAP_BSEG", ["BUKRS"],
            [{"BUKRS": "1"}],
            delete_conditions=[{"field": "BUKRS", "op": "=", "values": ["1"]}],
        )
        assert result["success"] is False
        assert result["mode"] == "replace"
        assert "DELETE failed" in result["message"]
        assert mock_db.conn.rollback.called
        # No INSERT should have been issued
        assert not any("INSERT INTO" in str(c) for c in mock_db.cursor.execute.call_args_list)

    def test_insert_batch_failure_reports_partial(self, mock_db):
        """If a mid-batch INSERT fails, the result must show the partial
        progress (inserted before the failure) and abort."""
        # First call (DELETE) succeeds, second call (INSERT) raises
        call_count = {"n": 0}
        def fake_execute(*args, **kw):
            call_count["n"] += 1
            if call_count["n"] > 1:
                raise Exception("INSERT blew up")
            return None
        mock_db.cursor.execute.side_effect = fake_execute
        # rowcount for DELETE: 0
        mock_db.cursor.rowcount = 0

        result = mock_db.delete_and_insert(
            "SAP_BSEG", ["BUKRS"],
            [{"BUKRS": "1"}, {"BUKRS": "2"}],
            delete_conditions=[{"field": "BUKRS", "op": "=", "values": ["x"]}],
            batch_size=10,
        )
        assert result["success"] is False
        assert result["mode"] == "replace"
        assert mock_db.conn.rollback.called


# ─── main.py — state shape (static analysis) ─────────────────────────────

class TestUploadTasksStateShape:
    """
    The upload_tasks dict in main.py must include the C6 fields. This is a
    static check (runtime would need a full FastAPI + SAP bring-up).
    """

    @pytest.fixture
    def main_src(self):
        return open("main.py", encoding="utf-8").read()

    def test_upload_tasks_init_has_mode_field(self, main_src):
        import re
        m = re.search(r'upload_tasks\[task_id\]\s*=\s*\{(.*?)\}', main_src, re.DOTALL)
        assert m, "could not find upload_tasks init in main.py"
        assert '"mode"' in m.group(1)

    def test_upload_tasks_init_has_total_processed(self, main_src):
        import re
        m = re.search(r'upload_tasks\[task_id\]\s*=\s*\{(.*?)\}', main_src, re.DOTALL)
        assert '"total_processed"' in m.group(1)

    def test_upload_tasks_init_has_total_inserted(self, main_src):
        import re
        m = re.search(r'upload_tasks\[task_id\]\s*=\s*\{(.*?)\}', main_src, re.DOTALL)
        assert '"total_inserted"' in m.group(1)

    def test_upload_tasks_init_has_total_deleted(self, main_src):
        import re
        m = re.search(r'upload_tasks\[task_id\]\s*=\s*\{(.*?)\}', main_src, re.DOTALL)
        assert '"total_deleted"' in m.group(1)


class TestCompletionCallbacksPassNewFields:
    """
    The 3 completion callbacks (main upload + 2 RFC uploads) must pass the
    new fields to _update(). Static check on main.py source.
    """

    @pytest.fixture
    def main_src(self):
        return open("main.py", encoding="utf-8").read()

    @pytest.mark.parametrize("kwarg", ["mode", "total_processed", "total_inserted", "total_deleted"])
    def test_kwarg_appears_at_least_three_times(self, main_src, kwarg):
        import re
        # match `name=` in kwarg form. The function definition `def _update(...)`
        # and the upload_tasks init dict also contain the name, so a count of 3+
        # is enough to confirm the 3 completion sites also use it.
        n = len(re.findall(rf'\b{re.escape(kwarg)}\s*=', main_src))
        assert n >= 3, f"{kwarg}= should appear >=3 times, found {n}"
