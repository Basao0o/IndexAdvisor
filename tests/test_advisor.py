import sqlite3

import pytest

from advisor.analyzer import analyze_plan, extract_columns
from advisor.plan import parse_explain_json
from advisor.service import QueryError, analyze_query, validate_sql


def seq_plan(filter_, removed=990_000, rows=10_000, sort=None):
    scan = {"Node Type": "Seq Scan", "Relation Name": "orders", "Alias": "orders", "Total Cost": 20000,
            "Plan Rows": rows, "Actual Rows": rows, "Actual Loops": 1, "Actual Total Time": 120.0,
            "Filter": filter_, "Rows Removed by Filter": removed}
    plan = scan
    if sort:
        plan = {"Node Type": "Sort", "Sort Key": sort, "Sort Method": "external merge", "Sort Space Type": "Disk",
                "Sort Space Used": 4000, "Total Cost": 30000, "Plan Rows": rows, "Actual Rows": rows,
                "Actual Loops": 1, "Actual Total Time": 260.0, "Plans": [scan]}
    return [{"Plan": plan, "Planning Time": 0.2, "Execution Time": plan["Actual Total Time"]}]


def test_extract_columns_handles_casts_functions_and_literals():
    eq, rng = extract_columns("(((status)::text = 'paid'::text) AND (created_at > '2024-01-01'::date) "
                              "AND (lower(email) = 'x'::text) AND (note = 'a = b'::text))")
    assert eq == ["status", "note"]
    assert rng == ["created_at"]


def test_seq_scan_finding_and_index_sql():
    p = parse_explain_json(seq_plan("((status)::text = 'refunded'::text)"))
    findings, sugg = analyze_plan(p.root, {})
    assert findings[0].kind == "seq_scan" and findings[0].severity == "critical"
    assert sugg[0].sql == "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_orders_status ON orders (status);"


def test_sort_merges_equality_filter_and_supersedes_prefix_index():
    p = parse_explain_json(seq_plan("((status)::text = 'pending'::text)", sort=["orders.created_at DESC"]))
    findings, sugg = analyze_plan(p.root, {})
    assert [s.columns for s in sugg] == [["status", "created_at DESC"]]
    assert any(f.kind == "sort" and f.severity == "critical" for f in findings)


def test_existing_index_is_not_suggested_again():
    p = parse_explain_json(seq_plan("((status)::text = 'refunded'::text)"))
    findings, sugg = analyze_plan(p.root, {"orders": [["status", "id"]]})
    assert sugg == [] and "already exists" in findings[0].detail


def test_small_tables_are_ignored():
    p = parse_explain_json(seq_plan("(status = 'x'::text)", removed=50, rows=10))
    assert analyze_plan(p.root, {})[0] == []


def test_validation():
    assert validate_sql("SELECT 1;") == "SELECT 1"
    with pytest.raises(QueryError):
        validate_sql("SELECT 1; DROP TABLE users")
    with pytest.raises(QueryError):
        validate_sql("DELETE FROM users")
    assert validate_sql("DELETE FROM users", allow_dml=True)


@pytest.fixture()
def sqlite_db(tmp_path):
    path = tmp_path / "t.db"
    c = sqlite3.connect(path)
    c.executescript("CREATE TABLE orders (id INTEGER PRIMARY KEY, user_id INT, status TEXT, created_at TEXT);")
    c.executemany("INSERT INTO orders (user_id, status, created_at) VALUES (?,?,?)",
                  ((i % 500, "refunded" if i % 200 == 0 else "paid", f"2025-01-{i % 28 + 1:02d}") for i in range(30_000)))
    c.commit()
    c.close()
    return f"sqlite:///{path}"


def test_sqlite_end_to_end_with_verification(sqlite_db):
    r = analyze_query(sqlite_db, "SELECT id FROM orders WHERE status = 'refunded' ORDER BY created_at",
                      verify=True, min_rows=1000)
    assert r["suggestions"][0]["columns"] == ["status", "created_at"]
    assert r["verification"]["speedup"] > 1
    assert r["verification"]["indexes_used"]
    # nothing persisted
    c = sqlite3.connect(sqlite_db[len("sqlite:///"):])
    assert c.execute("SELECT count(*) FROM sqlite_master WHERE type='index'").fetchone()[0] == 0
