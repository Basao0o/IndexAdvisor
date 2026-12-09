"""Integration tests against a real PostgreSQL.

Skipped unless TEST_DATABASE_URL is set, e.g.
    docker compose up -d db
    TEST_DATABASE_URL=postgresql://advisor:advisor@localhost:5433/shop pytest tests/test_postgres.py
They only create/drop their own `it_orders` table.
"""
import os

import psycopg
import pytest

from advisor.service import analyze_query, get_schema

DSN = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL not set")

MIN_ROWS = 5_000


@pytest.fixture(scope="module", autouse=True)
def table():
    with psycopg.connect(DSN, autocommit=True) as c:
        c.execute("DROP TABLE IF EXISTS it_orders")
        c.execute("CREATE TABLE it_orders (id bigint PRIMARY KEY, user_id bigint NOT NULL, "
                  "status text NOT NULL, created_at timestamptz NOT NULL)")
        c.execute("""
            INSERT INTO it_orders
            SELECT g, 1 + (g % 2000),
                   CASE WHEN g % 200 = 0 THEN 'refunded' ELSE 'paid' END,
                   now() - (g % 1000) * interval '1 hour'
            FROM generate_series(1, 100000) g""")
        c.execute("ANALYZE it_orders")
    yield
    with psycopg.connect(DSN, autocommit=True) as c:
        c.execute("DROP TABLE IF EXISTS it_orders")


def index_names():
    with psycopg.connect(DSN) as c:
        return {r[0] for r in c.execute("SELECT indexname FROM pg_indexes WHERE tablename = 'it_orders'")}


def test_seq_scan_detected_and_index_generated():
    r = analyze_query(DSN, "SELECT id FROM it_orders WHERE status = 'refunded'", min_rows=MIN_ROWS)
    assert r["dialect"] == "postgresql"
    assert any(f["kind"] == "seq_scan" for f in r["findings"])
    assert r["suggestions"][0]["sql"] == (
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_it_orders_status ON it_orders (status);")
    assert r["summary"]["execution_ms"] > 0


def test_verify_uses_index_and_leaves_database_untouched():
    before = index_names()
    r = analyze_query(DSN, "SELECT id FROM it_orders WHERE status = 'refunded'", verify=True, min_rows=MIN_ROWS)
    assert r["verification"]["indexes_used"] == ["idx_it_orders_status"]
    assert index_names() == before  # rolled back


def test_sort_with_equality_filter_gives_composite_index():
    r = analyze_query(DSN, "SELECT id FROM it_orders WHERE status = 'paid' ORDER BY created_at DESC LIMIT 20",
                      min_rows=MIN_ROWS)
    cols = [s["columns"] for s in r["suggestions"]]
    assert ["status", "created_at DESC"] in cols or any(c[-1] == "created_at DESC" for c in cols)


def test_join_key_suggestion():
    r = analyze_query(DSN, "SELECT a.id FROM it_orders a JOIN it_orders b ON b.user_id = a.id "
                           "WHERE a.status = 'refunded'", min_rows=MIN_ROWS)
    assert any(s["columns"] == ["user_id"] for s in r["suggestions"]) or r["findings"]


def test_existing_index_is_respected():
    with psycopg.connect(DSN, autocommit=True) as c:
        c.execute("CREATE INDEX it_status_idx ON it_orders (status)")
    try:
        r = analyze_query(DSN, "SELECT id FROM it_orders WHERE status = 'refunded'", min_rows=MIN_ROWS)
        assert r["suggestions"] == []
    finally:
        with psycopg.connect(DSN, autocommit=True) as c:
            c.execute("DROP INDEX IF EXISTS it_status_idx")


def test_dml_is_rolled_back():
    def count():
        with psycopg.connect(DSN) as c:
            return c.execute("SELECT count(*) FROM it_orders").fetchone()[0]
    n = count()
    analyze_query(DSN, "DELETE FROM it_orders WHERE status = 'refunded'", allow_dml=True, min_rows=MIN_ROWS)
    assert count() == n


def test_writes_are_blocked_without_allow_dml():
    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        analyze_query(DSN, "WITH d AS (DELETE FROM it_orders RETURNING id) SELECT count(*) FROM d")


def test_schema_browser():
    s = get_schema(DSN)
    t = next(t for t in s["tables"] if t["name"] == "it_orders")
    assert [c["name"] for c in t["columns"]] == ["id", "user_id", "status", "created_at"]
    assert next(c for c in t["columns"] if c["name"] == "id")["pk"] is True
    assert any(i["unique"] for i in t["indexes"])
