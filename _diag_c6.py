"""
One-shot diagnostic for the C6 progress-counter semantics fix.

Verifies:
  1. db_client.merge_upsert returns the C6-honest shape
     ({success, mode: "merge", processed, inserted: 0, deleted: 0, message})
     and does NOT include the lying "updated" field.
  2. db_client.delete_and_insert returns the new shape
     ({success, mode: "replace", processed, inserted, deleted, message}).
  3. Empty-data case returns the same shape (zero counts, mode set).
  4. Batch-failure case returns the same shape (success: False, partial counts).
  5. delete_conditions=None works (skips DELETE cleanly, doesn't crash) — the
     C4-regression fix: previously RFC upload callers passed `""` positionally
     which was falsy → DELETE was silently skipped, so we now pass None
     explicitly.
  6. main.py upload_tasks state shape: on completion, the dict has
     `mode`, `total_processed`, `total_inserted`, `total_deleted` populated.
  7. The final result.message is mode-aware (replace vs merge).

Runs WITHOUT a real DB by mocking cursor/conn.

Run from project root:  python _diag_c6.py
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
print("C6 Progress-Counter Semantics Diagnostic")
print("=" * 60)


def expect(label, got, want):
    ok = got == want
    mark = "OK  " if ok else "FAIL"
    print(f"  [{mark}] {label}: got={got!r}, want={want!r}")
    return ok


def expect_in(label, needle, haystack):
    ok = needle in haystack
    mark = "OK  " if ok else "FAIL"
    print(f"  [{mark}] {label}: needle={needle!r} in haystack")
    return ok


def expect_not_in(label, needle, haystack):
    ok = needle not in haystack
    mark = "OK  " if ok else "FAIL"
    print(f"  [{mark}] {label}: needle={needle!r} NOT in haystack")
    return ok


# ── Mock helper: build a SAP_DB instance with no real connection ──────
def make_db():
    db = db_client.DatabaseClient.__new__(db_client.DatabaseClient)
    db.cursor = MagicMock()
    db.conn = MagicMock()
    db.conn.commit = MagicMock()
    db.conn.rollback = MagicMock()
    db._current_table = ""
    # _detect_date_columns is called by both merge_upsert and delete_and_insert;
    # make it return empty set so we don't try to introspect SQL Server.
    db._detect_date_columns = MagicMock(return_value=set())
    return db


# ── 1. merge_upsert — happy path: 2 rows, single batch ─────────────────
print("\n[1] merge_upsert happy path — 2 rows in 1 batch")
db = make_db()
data = [
    {"BUKRS": "1000", "GJAHR": "2026", "DMBTR": "100.00"},
    {"BUKRS": "2000", "GJAHR": "2026", "DMBTR": "200.00"},
]
res = db.merge_upsert(
    "SAP_BSEG", ["BUKRS", "GJAHR"], ["BUKRS", "GJAHR", "DMBTR"], data,
    batch_size=10,
)
ok1  = expect("success",     res.get("success"),    True)
ok2  = expect("mode",        res.get("mode"),       "merge")
ok3  = expect("processed",   res.get("processed"),  2)
ok4  = expect("inserted",    res.get("inserted"),   0)   # honest: merge doesn't branch
ok5  = expect("deleted",     res.get("deleted"),    0)
ok6  = expect_not_in("no lying 'updated' field",  "updated", res)
ok7  = expect_in("message mentions 'merge' + count",  "merge", res.get("message", ""))


# ── 2. merge_upsert — empty data ───────────────────────────────────────
print("\n[2] merge_upsert empty data — short-circuit, no cursor calls")
db = make_db()
res = db.merge_upsert("SAP_BSEG", ["BUKRS"], ["BUKRS"], [])
ok8  = expect("success",     res.get("success"),    True)
ok9  = expect("mode",        res.get("mode"),       "merge")
ok10 = expect("processed",   res.get("processed"),  0)
ok11 = expect("inserted",    res.get("inserted"),   0)
ok12 = expect("deleted",     res.get("deleted"),    0)
ok13 = expect_not_in("no lying 'updated' field",  "updated", res)
# cursor.execute must NOT have been called for empty data
ok14 = (not db.cursor.execute.called)
print(f"  [{'OK  ' if ok14 else 'FAIL'}] cursor.execute not called: {ok14}")


# ── 3. merge_upsert — batch failure: cursor.execute raises ─────────────
print("\n[3] merge_upsert batch failure — partial processed reported, success=False")
db = make_db()
db.cursor.execute.side_effect = Exception("MERGE blew up")
res = db.merge_upsert("SAP_BSEG", ["BUKRS"], ["BUKRS", "DMBTR"],
                      [{"BUKRS": "1", "DMBTR": "1"}, {"BUKRS": "2", "DMBTR": "2"}],
                      batch_size=10)
ok15 = expect("success",     res.get("success"),    False)
ok16 = expect("mode",        res.get("mode"),       "merge")
ok17 = expect("processed",   res.get("processed"),  0)   # nothing committed before error
ok18 = expect("inserted",    res.get("inserted"),   0)
ok19 = expect("deleted",     res.get("deleted"),    0)
ok20 = expect_not_in("no lying 'updated' field",  "updated", res)
ok21 = db.conn.rollback.called
print(f"  [{'OK  ' if ok21 else 'FAIL'}] conn.rollback was called: {ok21}")


# ── 4. delete_and_insert — happy path: 1 row, IN conditions, mock rowcount=5 ─
print("\n[4] delete_and_insert happy path — 3 rows inserted, 5 deleted")
db = make_db()
db.cursor.rowcount = 5
res = db.delete_and_insert(
    "SAP_BSEG", ["BUKRS", "GJAHR", "DMBTR"],
    [{"BUKRS": "1", "GJAHR": "2026", "DMBTR": "1"},
     {"BUKRS": "2", "GJAHR": "2026", "DMBTR": "2"},
     {"BUKRS": "3", "GJAHR": "2026", "DMBTR": "3"}],
    delete_conditions=[{"field": "BUKRS", "op": "IN", "values": ["1000", "2000"]}],
    batch_size=10,
)
ok22 = expect("success",     res.get("success"),    True)
ok23 = expect("mode",        res.get("mode"),       "replace")
ok24 = expect("processed",   res.get("processed"),  3)
ok25 = expect("inserted",    res.get("inserted"),   3)
ok26 = expect("deleted",     res.get("deleted"),    5)
ok27 = expect_not_in("no 'updated' field in replace mode",  "updated", res)
ok28 = expect_in("message mentions '删除' + '插入'",
               "删除", res.get("message", ""))
ok29 = expect_in("message mentions '删除' + '插入'",
               "插入", res.get("message", ""))


# ── 5. delete_and_insert — empty data, short-circuit ───────────────────
print("\n[5] delete_and_insert empty data — short-circuit")
db = make_db()
res = db.delete_and_insert(
    "SAP_BSEG", ["BUKRS"], [],
    delete_conditions=[{"field": "BUKRS", "op": "IN", "values": ["1"]}],
)
ok30 = expect("success",     res.get("success"),    True)
ok31 = expect("mode",        res.get("mode"),       "replace")
ok32 = expect("processed",   res.get("processed"),  0)
ok33 = expect("inserted",    res.get("inserted"),   0)
ok34 = expect("deleted",     res.get("deleted"),    0)
ok35 = expect_not_in("no 'updated' field",  "updated", res)
# DELETE statement must NOT have been executed
ok36 = (not any("DELETE FROM" in str(c) for c in db.cursor.execute.call_args_list))
print(f"  [{'OK  ' if ok36 else 'FAIL'}] no DELETE statement issued for empty data: {ok36}")


# ── 6. C4-regression fix: delete_conditions=None skips DELETE cleanly ─
print("\n[6] C4 regression: delete_conditions=None must skip DELETE, not crash")
db = make_db()
res = db.delete_and_insert(
    "SAP_BSEG", ["BUKRS", "DMBTR"],
    [{"BUKRS": "1", "DMBTR": "1"}, {"BUKRS": "2", "DMBTR": "2"}],
    delete_conditions=None,
    batch_size=10,
)
ok37 = expect("success",     res.get("success"),    True)
ok38 = expect("mode",        res.get("mode"),       "replace")
ok39 = expect("processed",   res.get("processed"),  2)
ok40 = expect("inserted",    res.get("inserted"),   2)
ok41 = expect("deleted",     res.get("deleted"),    0)   # DELETE was skipped → 0
# No DELETE statement should appear in cursor calls
ok42 = (not any("DELETE FROM" in str(c) for c in db.cursor.execute.call_args_list))
print(f"  [{'OK  ' if ok42 else 'FAIL'}] no DELETE statement issued: {ok42}")
# An INSERT must have been issued (twice, once per row)
ok43 = sum("INSERT INTO" in str(c) for c in db.cursor.execute.call_args_list) == 2
print(f"  [{'OK  ' if ok43 else 'FAIL'}] exactly 2 INSERTs issued: {ok43}")


# ── 7. delete_and_insert — DELETE failure aborts, doesn't continue to INSERT
print("\n[7] delete_and_insert DELETE failure — abort before INSERT")
db = make_db()
db.cursor.execute.side_effect = Exception("DELETE blew up")
res = db.delete_and_insert(
    "SAP_BSEG", ["BUKRS"],
    [{"BUKRS": "1"}],
    delete_conditions=[{"field": "BUKRS", "op": "=", "values": ["1"]}],
    batch_size=10,
)
ok44 = expect("success",     res.get("success"),    False)
ok45 = expect("mode",        res.get("mode"),       "replace")
ok46 = expect("processed",   res.get("processed"),  0)
ok47 = expect("inserted",    res.get("inserted"),   0)
ok48 = expect("deleted",     res.get("deleted"),    0)
ok49 = db.conn.rollback.called
print(f"  [{'OK  ' if ok49 else 'FAIL'}] conn.rollback was called: {ok49}")
# No INSERT should have been issued
ok50 = (not any("INSERT INTO" in str(c) for c in db.cursor.execute.call_args_list))
print(f"  [{'OK  ' if ok50 else 'FAIL'}] no INSERT issued after DELETE failure: {ok50}")


# ── 8. Schema check: upload_tasks dict shape ───────────────────────────
print("\n[8] main.py upload_tasks state shape — mode-aware counter fields present")
# Parse the source to make sure all required fields are set in the init dict.
# This is a static check — runtime would require bringing up FastAPI + SAP.
import re
src = open("main.py", encoding="utf-8").read()
m = re.search(r'upload_tasks\[task_id\]\s*=\s*\{(.*?)\}', src, re.DOTALL)
assert m, "could not find upload_tasks init in main.py"
init_body = m.group(1)
required_fields = ['"mode"', '"total_processed"', '"total_inserted"', '"total_deleted"']
oks = []
for f in required_fields:
    ok = f in init_body
    oks.append(ok)
    print(f"  [{'OK  ' if ok else 'FAIL'}] upload_tasks init has {f}: {ok}")
ok51 = all(oks)


# ── 9. Static check: completion calls pass the new fields ──────────────
print("\n[9] main.py completion calls pass mode + total_processed + total_inserted + total_deleted")
# Count occurrences of each kwarg across the file
def count_kwarg(name, src):
    # match `name=` in kwarg form (not in dict literals)
    return len(re.findall(rf'\b{re.escape(name)}\s*=', src))
n_mode          = count_kwarg('mode',          src)
n_total_proc    = count_kwarg('total_processed', src)
n_total_ins     = count_kwarg('total_inserted', src)
n_total_del     = count_kwarg('total_deleted',  src)
ok52 = n_mode       >= 3
print(f"  [{'OK  ' if ok52 else 'FAIL'}] mode= appears >=3 times: {n_mode}")
ok53 = n_total_proc >= 3
print(f"  [{'OK  ' if ok53 else 'FAIL'}] total_processed= appears >=3 times: {n_total_proc}")
ok54 = n_total_ins  >= 3
print(f"  [{'OK  ' if ok54 else 'FAIL'}] total_inserted= appears >=3 times: {n_total_ins}")
ok55 = n_total_del  >= 3
print(f"  [{'OK  ' if ok55 else 'FAIL'}] total_deleted= appears >=3 times: {n_total_del}")


# ── 10. Static check: app.js shows mode-aware message ──────────────────
print("\n[10] static/app.js shows mode-aware completion message")
js = open("static/app.js", encoding="utf-8").read()
ok56 = "total_processed" in js
print(f"  [{'OK  ' if ok56 else 'FAIL'}] app.js references total_processed: {ok56}")
ok57 = "t.mode" in js
print(f"  [{'OK  ' if ok57 else 'FAIL'}] app.js references t.mode: {ok57}")
ok58 = "替换完成" in js
print(f"  [{'OK  ' if ok58 else 'FAIL'}] app.js has replace-mode 替换完成 string: {ok58}")
ok59 = "merge 模式" in js
print(f"  [{'OK  ' if ok59 else 'FAIL'}] app.js has merge-mode merge 模式 string: {ok59}")
# pollRfcProgress and pollProgress both use total_processed
ok60 = js.count("total_processed") >= 4
print(f"  [{'OK  ' if ok60 else 'FAIL'}] total_processed appears >=4 times (2 polls, 2 fallbacks): {js.count('total_processed')}")


# ── tally ──────────────────────────────────────────────────────────────
all_oks = [ok1, ok2, ok3, ok4, ok5, ok6, ok7, ok8, ok9, ok10, ok11, ok12, ok13, ok14,
           ok15, ok16, ok17, ok18, ok19, ok20, ok21,
           ok22, ok23, ok24, ok25, ok26, ok27, ok28, ok29,
           ok30, ok31, ok32, ok33, ok34, ok35, ok36,
           ok37, ok38, ok39, ok40, ok41, ok42, ok43,
           ok44, ok45, ok46, ok47, ok48, ok49, ok50,
           ok51, ok52, ok53, ok54, ok55,
           ok56, ok57, ok58, ok59, ok60]
total = len(all_oks)
passed = sum(1 for x in all_oks if x)
print()
print("=" * 60)
print(f"  RESULT: {passed}/{total} assertions passed")
print("=" * 60)
sys.exit(0 if passed == total else 1)
