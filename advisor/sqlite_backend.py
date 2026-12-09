"""SQLite backend: EXPLAIN QUERY PLAN + SQL-text heuristics (SQLite has no EXPLAIN ANALYZE)."""
from __future__ import annotations

import os
import re
import sqlite3
import time
from typing import Any, Dict, List, Optional, Tuple

from .errors import QueryError
from .analyzer import ExistingIndexes, Finding, IndexSuggestion, _STR_RE, finalize, _fmt_rows
from .plan import PlanNode

_KEYWORDS = r"WHERE|JOIN|LEFT|RIGHT|INNER|OUTER|CROSS|ON|ORDER|GROUP|LIMIT|HAVING|UNION|USING|NATURAL|SET"
_TABLE_RE = re.compile(rf"\b(?:FROM|JOIN)\s+\"?(\w+)\"?(?:\s+(?:AS\s+)?(?!(?:{_KEYWORDS})\b)\"?(\w+)\"?)?", re.I)
_PRED_RE = re.compile(
    r"(?<![\w.])(?:(\w+)\.)?(\w+)\s*(==|=|<>|!=|<=|>=|<|>|\bBETWEEN\b|\bIN\b)\s*(?:(\w+)\.(\w+))?", re.I)
_ORDER_RE = re.compile(r"\bORDER\s+BY\s+(.*?)(?=\bLIMIT\b|$)", re.I | re.S)


def _db_path(dsn: str) -> str:
    p = re.sub(r"^sqlite:(///)?", "", dsn)
    return p or ":memory:"


def _connect(dsn: str) -> sqlite3.Connection:
    path = _db_path(dsn)
    if path != ":memory:" and not os.path.exists(path):
        raise QueryError(f"SQLite file not found: {path}")
    return sqlite3.connect(path, isolation_level=None)


def schema(dsn: str) -> Dict[str, Any]:
    conn = _connect(dsn)
    try:
        tables = []
        for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
                                 "ORDER BY name").fetchall():
            info = conn.execute(f'PRAGMA table_info("{t}")').fetchall()
            idxs = []
            for idx in conn.execute(f'PRAGMA index_list("{t}")').fetchall():
                cols = [r[2] for r in conn.execute(f'PRAGMA index_info("{idx[1]}")').fetchall() if r[2]]
                idxs.append({"name": idx[1], "columns": ", ".join(cols), "unique": bool(idx[2])})
            tables.append({
                "name": t,
                "rows": conn.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0],
                "columns": [{"name": r[1], "type": r[2] or "", "pk": bool(r[5])} for r in info],
                "indexes": idxs,
            })
        return {"dialect": "sqlite", "tables": tables}
    finally:
        conn.close()


def _schema(conn: sqlite3.Connection) -> Tuple[Dict[str, List[str]], ExistingIndexes]:
    cols: Dict[str, List[str]] = {}
    existing: ExistingIndexes = {}
    for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
        info = conn.execute(f'PRAGMA table_info("{t}")').fetchall()
        cols[t] = [r[1] for r in info]
        pks = [r[1] for r in info if r[5]]
        if len(pks) == 1:
            existing.setdefault(t, []).append(pks)
        for idx in conn.execute(f'PRAGMA index_list("{t}")').fetchall():
            ic = [r[2] for r in conn.execute(f'PRAGMA index_info("{idx[1]}")').fetchall()]
            if all(ic):
                existing.setdefault(t, []).append(ic)
    return cols, existing


class _Query:
    """Light-weight extraction of tables/aliases/predicates/ORDER BY from SQL text."""

    def __init__(self, sql: str, schema: Dict[str, List[str]]):
        text = _STR_RE.sub("?", sql)
        self.schema = schema
        self.alias: Dict[str, str] = {}
        self.tables: List[str] = []
        lower = {t.lower(): t for t in schema}
        for t, a in _TABLE_RE.findall(text):
            if t.lower() in lower:
                real = lower[t.lower()]
                self.tables.append(real)
                self.alias[real.lower()] = real
                if a:
                    self.alias[a.lower()] = real
        self.preds: Dict[str, List[Tuple[str, str, bool]]] = {}  # table -> [(col, 'eq'|'range', is_join)]
        body = re.split(r"\bFROM\b", text, maxsplit=1, flags=re.I)[-1]
        for q, c, op, rq, rc in _PRED_RE.findall(body):
            kind = "eq" if op.upper() in ("=", "==", "IN") else "range" if op != "<>" and op != "!=" else None
            if kind:
                self._add(q, c, kind, bool(rq))
                if rq:
                    self._add(rq, rc, "eq", True)
        m = _ORDER_RE.search(text)
        self.order: List[Tuple[Optional[str], str, str]] = []
        if m:
            for part in m.group(1).split(","):
                mm = re.match(r"\s*(?:(\w+)\.)?(\w+)(?:\s+(ASC|DESC))?\s*$", part, re.I)
                if mm:
                    self.order.append((mm.group(1), mm.group(2), (mm.group(3) or "").upper()))

    def resolve(self, qual: Optional[str], col: str) -> Optional[str]:
        if qual:
            t = self.alias.get(qual.lower())
            return t if t and col in self.schema[t] else None
        return next((t for t in self.tables if col in self.schema[t]), None)

    def _add(self, qual: Optional[str], col: str, kind: str, is_join: bool) -> None:
        t = self.resolve(qual, col)
        if t and (col, kind, is_join) not in self.preds.setdefault(t, []):
            self.preds[t].append((col, kind, is_join))

    def columns_for(self, table: str, include_joins: bool) -> Tuple[List[str], List[str]]:
        eq = [c for c, k, j in self.preds.get(table, []) if k == "eq" and (include_joins or not j)]
        rg = [c for c, k, j in self.preds.get(table, []) if k == "range" and (include_joins or not j) and c not in eq]
        return eq, rg


def _build_tree(rows: List[Tuple[int, int, int, str]]) -> PlanNode:
    root = PlanNode(id=0, node_type="QUERY PLAN")
    nodes = {0: root}
    for rid, parent, _, detail in rows:
        n = PlanNode(id=rid, node_type=detail)
        nodes[rid] = n
        nodes.get(parent, root).children.append(n)
    return root


def analyze(dsn: str, sql: str, verify: bool = False, allow_dml: bool = False,
            min_rows: int = 10_000) -> Dict[str, Any]:
    conn = _connect(dsn)
    try:
        conn.execute("PRAGMA query_only = ON")
        schema, existing = _schema(conn)
        q = _Query(sql, schema)
        plan_rows = conn.execute("EXPLAIN QUERY PLAN " + sql).fetchall()
        t0 = time.perf_counter()
        result_rows = len(conn.execute(sql).fetchall())
        elapsed = (time.perf_counter() - t0) * 1000
        sizes: Dict[str, int] = {}

        def size(t: str) -> int:
            if t not in sizes:
                sizes[t] = conn.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0]
            return sizes[t]

        findings: List[Finding] = []
        first = True
        for rid, _, _, detail in plan_rows:
            m = re.match(r"^(?:SCAN|SEARCH) (?:TABLE )?(\w+)(?: AS (\w+))?(.*)$", detail)
            if m and not first_is_dummy(detail):
                name, alias_, rest = m.group(1), m.group(2), m.group(3)
                table = q.alias.get((alias_ or name).lower())
                outer = first
                first = False
                if table and detail.startswith("SCAN") and "INDEX" not in rest and size(table) >= min_rows:
                    eq, rg = q.columns_for(table, include_joins=not outer)
                    cols = eq + rg[:1]
                    sugg = (IndexSuggestion(table, cols, "Equality columns first, then one range column, so the "
                                                          "full table scan becomes an index search.", concurrently=False) if cols else None)
                    findings.append(Finding(
                        "critical" if size(table) >= 10 * min_rows else "warning", "seq_scan", rid,
                        f"Full table SCAN on {table}",
                        f"SQLite reads all {_fmt_rows(size(table))} rows of {table}"
                        + ("" if cols else " (no indexable predicate found; the query may need every row).")
                        + ".", sugg))
            if "USE TEMP B-TREE FOR ORDER BY" in detail and q.order:
                tabs = {q.resolve(qual, c) for qual, c, _ in q.order}
                if len(tabs) == 1 and None not in tabs:
                    table = tabs.pop()
                    if size(table) >= min_rows:
                        sort_cols = [c + (" DESC" if d == "DESC" else "") for _, c, d in q.order]
                        lead = [c for c in q.columns_for(table, False)[0] if c not in [s.split()[0] for s in sort_cols]]
                        findings.append(Finding(
                            "warning", "sort", rid, f"Temporary B-tree used for ORDER BY on {table}",
                            f"SQLite sorts {_fmt_rows(size(table))} candidate rows in a temp structure.",
                            IndexSuggestion(table, lead + sort_cols, "Index returns rows in ORDER BY order, "
                                            "removing the temp sort.", concurrently=False)))
        findings, suggestions = finalize(findings, existing)

        verification = None
        if verify and suggestions:
            conn.execute("PRAGMA query_only = OFF")
            before = _best_time(conn, sql)
            conn.execute("BEGIN")
            try:
                for s in suggestions:
                    conn.execute(s.verify_sql.replace(" CONCURRENTLY", ""))
                after = _best_time(conn, sql)
                plan_after = conn.execute("EXPLAIN QUERY PLAN " + sql).fetchall()
            finally:
                conn.execute("ROLLBACK")
            names = [s.name for s in suggestions]
            verification = {
                "before_ms": round(before, 3), "after_ms": round(after, 3),
                "speedup": round(before / max(after, 1e-6), 2),
                "indexes_used": [n for n in names if any(n in r[3] for r in plan_after)],
                "plan_after": _build_tree(plan_after).to_dict(),
                "note": "Indexes were created inside a transaction and rolled back; nothing was changed.",
            }
        return {
            "dialect": "sqlite",
            "summary": {"planning_ms": None, "execution_ms": round(elapsed, 3), "total_cost": None,
                        "rows": result_rows},
            "plan": _build_tree(plan_rows).to_dict(),
            "findings": [f.to_dict() for f in findings],
            "suggestions": [s.to_dict() for s in suggestions],
            "verification": verification,
        }
    finally:
        conn.close()


def first_is_dummy(detail: str) -> bool:
    return detail.startswith("SCAN CONSTANT") or detail.startswith("SCAN SUBQUERY")


def _best_time(conn: sqlite3.Connection, sql: str, runs: int = 3) -> float:
    best = float("inf")
    for _ in range(runs):
        t0 = time.perf_counter()
        conn.execute(sql).fetchall()
        best = min(best, (time.perf_counter() - t0) * 1000)
    return best
