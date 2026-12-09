"""PostgreSQL backend: EXPLAIN ANALYZE, catalog lookups and in-transaction index verification."""
from __future__ import annotations

import re
from typing import Any, Dict, List

import psycopg

from .analyzer import ExistingIndexes, IndexSuggestion, analyze_plan
from .plan import ParsedPlan, parse_explain_json

STATEMENT_TIMEOUT_MS = 60_000

_EXISTING_INDEXES_SQL = """
SELECT t.relname, array_agg(a.attname ORDER BY k.ord)
FROM pg_index i
JOIN pg_class t ON t.oid = i.indrelid
JOIN pg_namespace n ON n.oid = t.relnamespace
CROSS JOIN LATERAL unnest(i.indkey::int2[]) WITH ORDINALITY AS k(attnum, ord)
JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum
WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND i.indisvalid AND i.indexprs IS NULL AND i.indpred IS NULL
GROUP BY i.indexrelid, t.relname
"""


def _explain(conn: psycopg.Connection, sql: str, runs: int = 1) -> ParsedPlan:
    best = None
    for _ in range(runs):
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('statement_timeout', %s, true)", (str(STATEMENT_TIMEOUT_MS),))
            cur.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql)
            plan = parse_explain_json(cur.fetchone()[0])
        conn.rollback()  # EXPLAIN ANALYZE really executes the statement -> never keep its effects
        if best is None or plan.execution_ms < best.execution_ms:
            best = plan
    return best


def _existing_indexes(conn: psycopg.Connection) -> ExistingIndexes:
    out: ExistingIndexes = {}
    with conn.cursor() as cur:
        cur.execute(_EXISTING_INDEXES_SQL)
        for table, cols in cur.fetchall():
            out.setdefault(table, []).append(list(cols))
    conn.rollback()
    return out


def _verify(conn: psycopg.Connection, sql: str, suggestions: List[IndexSuggestion],
            baseline: ParsedPlan) -> Dict[str, Any]:
    """Create the suggested indexes inside a transaction, re-run, then roll everything back."""
    conn.read_only = False
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('statement_timeout', %s, true)", (str(STATEMENT_TIMEOUT_MS),))
            for s in suggestions:
                cur.execute(s.verify_sql)
            cur.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql)
            after = parse_explain_json(cur.fetchone()[0])
    finally:
        conn.rollback()
    used = sorted({n.index_name for n in after.root.walk() if n.index_name} &
                  {s.name for s in suggestions})
    return {
        "before_ms": round(baseline.execution_ms, 3),
        "after_ms": round(after.execution_ms, 3),
        "speedup": round(baseline.execution_ms / max(after.execution_ms, 1e-6), 2),
        "indexes_used": used,
        "plan_after": after.root.to_dict(),
        "note": "Indexes were created inside a transaction and rolled back; nothing was changed.",
    }


def analyze(dsn: str, sql: str, verify: bool = False, allow_dml: bool = False,
            min_rows: int = 10_000) -> Dict[str, Any]:
    with psycopg.connect(dsn, connect_timeout=5) as conn:
        conn.read_only = not allow_dml
        plan = _explain(conn, sql, runs=2 if verify else 1)
        existing = _existing_indexes(conn)
        findings, suggestions = analyze_plan(plan.root, existing, min_rows)
        verification = _verify(conn, sql, suggestions, plan) if (verify and suggestions) else None
    return {
        "dialect": "postgresql",
        "summary": {"planning_ms": round(plan.planning_ms, 3), "execution_ms": round(plan.execution_ms, 3),
                    "total_cost": round(plan.root.total_cost, 2), "rows": round(plan.root.total_actual_rows)},
        "plan": plan.root.to_dict(),
        "findings": [f.to_dict() for f in findings],
        "suggestions": [s.to_dict() for s in suggestions],
        "verification": verification,
    }


_SCHEMA_COLS_SQL = """
SELECT c.relname, GREATEST(c.reltuples, 0)::bigint, a.attname, format_type(a.atttypid, a.atttypmod)
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
WHERE c.relkind IN ('r', 'p') AND n.nspname = ANY (current_schemas(false))
ORDER BY c.relname, a.attnum
"""
_SCHEMA_IDX_SQL = """
SELECT tablename, indexname, indexdef FROM pg_indexes
WHERE schemaname = ANY (current_schemas(false)) ORDER BY tablename, indexname
"""


def schema(dsn: str) -> Dict[str, Any]:
    """Tables, columns, approximate row counts (reltuples) and indexes for the schema browser."""
    tables: Dict[str, Dict[str, Any]] = {}
    with psycopg.connect(dsn, connect_timeout=5) as conn:
        conn.read_only = True
        with conn.cursor() as cur:
            cur.execute(_SCHEMA_COLS_SQL)
            for rel, rows, col, typ in cur.fetchall():
                t = tables.setdefault(rel, {"name": rel, "rows": int(rows), "columns": [], "indexes": []})
                t["columns"].append({"name": col, "type": typ, "pk": False})
            cur.execute(_SCHEMA_IDX_SQL)
            for rel, name, definition in cur.fetchall():
                m = re.search(r"USING \w+ \((.*?)\)(?: WHERE .*)?$", definition)
                cols = m.group(1) if m else ""
                if rel in tables:
                    tables[rel]["indexes"].append({"name": name, "columns": cols,
                                                   "unique": " UNIQUE " in definition})
                    if name.endswith("_pkey"):
                        for c in tables[rel]["columns"]:
                            if c["name"] in [x.strip() for x in cols.split(",")]:
                                c["pk"] = True
        conn.rollback()
    return {"dialect": "postgresql", "tables": list(tables.values())}
