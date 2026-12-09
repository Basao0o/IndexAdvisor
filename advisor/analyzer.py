"""Bottleneck detection and index recommendation for PostgreSQL plans."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from .plan import PlanNode

ExistingIndexes = Dict[str, List[List[str]]]  # table -> [[col, col, ...], ...]


# --------------------------------------------------------------------------- models
@dataclass
class IndexSuggestion:
    table: str
    columns: List[str]  # may carry a direction, e.g. "created_at DESC"
    reason: str
    concurrently: bool = True  # PostgreSQL only

    @property
    def plain_columns(self) -> List[str]:
        return [c.split()[0] for c in self.columns]

    @property
    def name(self) -> str:
        raw = "idx_" + self.table + "_" + "_".join(self.plain_columns)
        return re.sub(r"\W", "_", raw)[:63]

    def _create(self, concurrently: bool) -> str:
        cols = ", ".join(quote_ident(c.split()[0]) + "".join(" " + w for w in c.split()[1:])
                         for c in self.columns)
        conc = " CONCURRENTLY" if concurrently else ""
        return f"CREATE INDEX{conc} IF NOT EXISTS {quote_ident(self.name)} ON {quote_ident(self.table)} ({cols});"

    @property
    def sql(self) -> str:
        return self._create(self.concurrently)

    @property
    def verify_sql(self) -> str:
        """Variant usable inside a transaction (CONCURRENTLY is not allowed there)."""
        return self._create(False)

    def to_dict(self) -> dict:
        return {"table": self.table, "columns": self.columns, "name": self.name,
                "reason": self.reason, "sql": self.sql}


@dataclass
class Finding:
    severity: str  # critical | warning | info
    kind: str
    node_id: int
    title: str
    detail: str
    suggestion: Optional[IndexSuggestion] = None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["suggestion"] = self.suggestion.to_dict() if self.suggestion else None
        d["help"] = HELP.get(self.kind)
        return d


# Plain-language explanations shown next to each finding ("Why is this slow?").
HELP: Dict[str, Dict[str, str]] = {
    "seq_scan": {
        "what": "A sequential scan reads every row of the table and throws away the ones that do not match the WHERE clause.",
        "why": "Cost grows linearly with table size: a query that needs 0.5% of the rows still pays for 100% of them.",
        "fix": "An index on the filtered columns lets the database jump straight to the matching rows.",
        "tradeoff": "Each index uses disk space and makes INSERT/UPDATE/DELETE a bit slower. Index only columns you filter on often.",
    },
    "full_scan": {
        "what": "The query reads the whole table and returns (almost) all of it.",
        "why": "That is inherently proportional to the table size; no index can skip work that is actually needed.",
        "fix": "Add a WHERE or LIMIT, select fewer columns, or pre-aggregate the data (materialized view / summary table).",
        "tradeoff": "Summary tables must be kept up to date.",
    },
    "low_selectivity": {
        "what": "The filter keeps a large share of the table.",
        "why": "Reading a big fraction of the table through an index is slower than a straight sequential scan, so the planner is right.",
        "fix": "Usually nothing. If the query is still slow, look at other nodes in the plan.",
        "tradeoff": "-",
    },
    "sort": {
        "what": "The database collects rows and sorts them to satisfy ORDER BY (or a merge join / DISTINCT).",
        "why": "Sorting is O(n log n) and must finish before the first row can be returned. When the data does not fit in work_mem it spills to disk, which is much slower.",
        "fix": "An index whose columns match the ORDER BY returns rows already sorted, so the Sort step disappears (and LIMIT can stop early).",
        "tradeoff": "A composite index is only useful for queries with the same leading columns and sort direction.",
    },
    "join": {
        "what": "One side of the join is read with a sequential scan to find matching rows by the join key.",
        "why": "Without an index on the join key the database must hash or scan the whole table instead of looking up only the rows it needs.",
        "fix": "Index the join column (foreign keys are not indexed automatically in PostgreSQL).",
        "tradeoff": "For joins that really touch most of the table a hash join without an index is fine; use verify to check.",
    },
    "hash_spill": {
        "what": "The in-memory hash table for a hash join did not fit into work_mem, so it was split into batches written to disk.",
        "why": "Extra disk I/O makes the join several times slower.",
        "fix": "Raise work_mem for the session (SET work_mem = '64MB') or make the hashed side smaller with a more selective filter.",
        "tradeoff": "work_mem is allocated per sort/hash node per connection; do not raise it globally without care.",
    },
    "misestimate": {
        "what": "The planner's row estimate is far from the real row count.",
        "why": "Plans are chosen from estimates; a wrong estimate can pick a nested loop where a hash join is better or vice versa.",
        "fix": "Run ANALYZE on the table, increase the column statistics target, or create extended statistics for correlated columns.",
        "tradeoff": "More statistics make ANALYZE and planning slightly slower.",
    },
}


def quote_ident(name: str) -> str:
    return name if re.fullmatch(r"[a-z_][a-z0-9_$]*", name) else '"' + name.replace('"', '""') + '"'


# --------------------------------------------------------------------------- expression parsing
_STR_RE = re.compile(r"'(?:[^']|'')*'")
_PRED_RE = re.compile(
    r"(?<![\w.:\"])(?:\"?\w+\"?\.)?\"?([A-Za-z_]\w*)\"?\)?(?:::[A-Za-z_ ]+?(?:\[\])?)?\)?"
    r"\s*(=|<>|!=|<=|>=|<|>|~~\*?|!~~\*?|~\*?)\s")
_JOIN_RE = re.compile(r"\(*\"?(\w+)\"?\.\"?(\w+)\"?\)*(?:::\w+)?\)*\s*=\s*\(*\"?(\w+)\"?\.\"?(\w+)\"?")
_SORT_KEY_RE = re.compile(r"^(?:\"?(\w+)\"?\.)?\"?(\w+)\"?(?:\s+(ASC|DESC))?(?:\s+NULLS\s+(?:FIRST|LAST))?$", re.I)


def extract_columns(expr: Optional[str]) -> Tuple[List[str], List[str]]:
    """Return (equality_columns, range_columns) that an index could serve."""
    if not expr:
        return [], []
    text = _STR_RE.sub("?", expr)
    eq: List[str] = []
    rng: List[str] = []
    for m in _PRED_RE.finditer(text):
        before = text[:m.start()]
        if re.search(r"\w\($", before):  # wrapped in a function call -> plain index is useless
            continue
        col, op = m.group(1), m.group(2)
        if op == "=":
            target = eq
        elif op in ("<", ">", "<=", ">="):
            target = rng
        else:
            continue
        if col.lower() not in {"and", "or", "not", "any", "all", "true", "false", "null"} and col not in target:
            target.append(col)
    return eq, [c for c in rng if c not in eq]


def _filter_columns(node: PlanNode) -> Tuple[List[str], List[str]]:
    eq: List[str] = []
    rng: List[str] = []
    for expr in (node.filter, node.index_cond, node.recheck_cond):
        e, r = extract_columns(expr)
        eq += [c for c in e if c not in eq]
        rng += [c for c in r if c not in rng]
    return eq, rng


# --------------------------------------------------------------------------- helpers
def _alias_map(root: PlanNode) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for n in root.walk():
        if n.relation:
            out[n.alias or n.relation] = n.relation
            out.setdefault(n.relation, n.relation)
    return out


def _covered(table: str, cols: Sequence[str], existing: ExistingIndexes) -> bool:
    return any(list(idx[:len(cols)]) == list(cols) for idx in existing.get(table, []))


def _fmt_rows(n: float) -> str:
    return f"{int(round(n)):,}".replace(",", " ")


def _fmt_ms(ms: float) -> str:
    return f"{ms / 1000:.2f} s" if ms >= 1000 else f"{ms:.1f} ms"


def _skip_wrappers(n: PlanNode) -> PlanNode:
    while n.node_type in ("Hash", "Materialize", "Memoize", "Sort", "Gather", "Gather Merge") and len(n.children) == 1:
        n = n.children[0]
    return n


# --------------------------------------------------------------------------- detectors
def _seq_scan(n: PlanNode, root: PlanNode, min_rows: int, out: List[Finding]) -> None:
    scanned, returned = n.rows_scanned, n.total_actual_rows
    if scanned < min_rows:
        return
    target = n.relation or "?"
    if not n.filter:
        out.append(Finding("info", "full_scan", n.id, f"Full scan of {target}",
                           f"Seq Scan reads {_fmt_rows(scanned)} rows and returns all of them "
                           f"({_fmt_ms(n.exclusive_time)}). An index would not help — the query needs "
                           "the whole table; consider adding a WHERE/LIMIT or pre-aggregating."))
        return
    eq, rng = _filter_columns(n)
    cols = eq + rng[:1]
    selectivity = returned / scanned if scanned else 1.0
    if selectivity > 0.2:
        out.append(Finding("info", "low_selectivity", n.id, f"Seq Scan on {target} is probably fine",
                           f"Filter keeps {selectivity:.0%} of {_fmt_rows(scanned)} rows; the planner is right "
                           "to prefer a sequential scan here."))
        return
    sev = "critical" if (scanned >= 10 * min_rows or n.time_share >= 0.3) else "warning"
    detail = (f"Scanned {_fmt_rows(scanned)} rows, kept {_fmt_rows(returned)} "
              f"({selectivity:.2%}), discarded {_fmt_rows(scanned - returned)} by filter; "
              f"{_fmt_ms(n.exclusive_time)} ({n.time_share:.0%} of query time).")
    sugg = None
    if cols:
        sugg = IndexSuggestion(
            target, cols,
            f"Equality columns first ({', '.join(eq) or '-'}), then range column "
            f"({rng[0] if rng else '-'}) so the filter becomes an index condition.")
    else:
        detail += " Filter has no simple column predicate an index could serve (function/expression?)."
    out.append(Finding(sev, "seq_scan", n.id, f"Seq Scan on large table {target}", detail, sugg))


def _sort(n: PlanNode, root: PlanNode, aliases: Dict[str, str], min_rows: int, out: List[Finding]) -> None:
    input_rows = sum(c.total_actual_rows for c in n.children) or n.total_actual_rows
    method = n.sort_method or ""
    external = "external" in method.lower()
    topn = "top-n" in method.lower()
    if input_rows < min_rows or not (external or topn or n.time_share >= 0.15):
        return
    rels = {c.relation for c in n.walk() if c.relation}
    cols: List[str] = []
    table: Optional[str] = None
    ok = bool(n.sort_key)
    for key in n.sort_key:
        m = _SORT_KEY_RE.match(key.strip())
        if not m:
            ok = False
            break
        qual, col, direction = m.group(1), m.group(2), m.group(3)
        rel = aliases.get(qual) if qual else (next(iter(rels)) if len(rels) == 1 else None)
        if rel is None or (table and rel != table):
            ok = False
            break
        table = rel
        cols.append(col + (f" {direction.upper()}" if direction and direction.upper() == "DESC" else ""))
    sugg = None
    if ok and table:
        eq: List[str] = []
        for s in n.walk():
            if s.relation == table:
                eq += [c for c in _filter_columns(s)[0] if c not in eq]
        lead = [c for c in eq if c not in [x.split()[0] for x in cols]]
        sugg = IndexSuggestion(table, lead + cols,
                               "Index delivers rows already ordered"
                               + (f" (after equality filter on {', '.join(lead)})" if lead else "")
                               + ", so the Sort node disappears.")
    sev = "critical" if external else "warning"
    why = ("spilled to disk (external merge)" if external else
           "top-N heapsort reads the whole input" if topn else f"{n.time_share:.0%} of query time")
    out.append(Finding(sev, "sort", n.id, f"Expensive Sort by {', '.join(n.sort_key)}",
                       f"Sorting {_fmt_rows(input_rows)} rows — {why}; {_fmt_ms(n.exclusive_time)}.", sugg))


def _join(n: PlanNode, aliases: Dict[str, str], min_rows: int, out: List[Finding]) -> None:
    cond = " ".join(filter(None, (n.hash_cond, n.merge_cond, n.join_filter)))
    pairs = _JOIN_RE.findall(_STR_RE.sub("?", cond))
    if not pairs:
        return
    seen = set()
    for a_alias, a_col, b_alias, b_col in pairs:
        for alias, col in ((a_alias, a_col), (b_alias, b_col)):
            rel = aliases.get(alias)
            if not rel or (rel, col) in seen:
                continue
            seen.add((rel, col))
            scan = next((s for s in n.walk() if s.relation == rel and (s.alias or s.relation) == alias
                         and "Seq Scan" in s.node_type), None)
            if scan is None or scan.rows_scanned < min_rows:
                continue
            sev = "warning" if (n.time_share >= 0.25 or n.loops > 100) else "info"
            out.append(Finding(
                sev, "join", n.id, f"{n.node_type} reads {rel} with a Seq Scan",
                f"Join condition {cond.strip()} — {rel} is read sequentially ({_fmt_rows(scan.rows_scanned)} rows). "
                f"The join itself takes {_fmt_ms(n.exclusive_time)} ({n.time_share:.0%}).",
                IndexSuggestion(rel, [col], f"Join key {rel}.{col} lets the planner use an index (nested loop / merge) "
                                            "instead of scanning and hashing the whole table.")))


def _hash_spill(n: PlanNode, out: List[Finding]) -> None:
    if n.node_type == "Hash" and n.hash_batches > 1:
        out.append(Finding("warning", "hash_spill", n.id, f"Hash spilled to disk ({n.hash_batches} batches)",
                           "The hash table did not fit in work_mem. Raise work_mem for this query "
                           "(SET work_mem = '64MB') or reduce the build side with a more selective filter."))


def _misestimate(n: PlanNode, out: List[Finding]) -> None:
    a, p = n.actual_rows, n.plan_rows
    if max(a, p) < 1000:
        return
    ratio = max(a, p) / max(min(a, p), 1)
    if ratio >= 50:
        out.append(Finding("info", "misestimate", n.id,
                           f"Row estimate off by {ratio:.0f}x on {n.node_type}{' ' + n.name if n.name else ''}",
                           f"Planner expected {_fmt_rows(p)} rows, got {_fmt_rows(a)} per loop. Stale or insufficient "
                           "statistics lead to bad plans: run ANALYZE, or raise the column's statistics target "
                           "(or create extended statistics for correlated columns)."))


# --------------------------------------------------------------------------- driver
def analyze_plan(root: PlanNode, existing: Optional[ExistingIndexes] = None,
                 min_rows: int = 10_000) -> Tuple[List[Finding], List[IndexSuggestion]]:
    existing = existing or {}
    aliases = _alias_map(root)
    findings: List[Finding] = []
    for n in root.walk():
        if "Seq Scan" in n.node_type and n.relation:
            _seq_scan(n, root, min_rows, findings)
        elif n.node_type in ("Sort", "Incremental Sort"):
            _sort(n, root, aliases, min_rows, findings)
        elif n.node_type in ("Hash Join", "Merge Join", "Nested Loop"):
            _join(n, aliases, min_rows, findings)
        _hash_spill(n, findings)
        _misestimate(n, findings)
    return finalize(findings, existing)


def finalize(findings: List[Finding], existing: ExistingIndexes) -> Tuple[List[Finding], List[IndexSuggestion]]:
    """Drop already-existing indexes, merge prefix-redundant ones and order by severity."""
    unique: Dict[str, IndexSuggestion] = {}
    for f in findings:
        s = f.suggestion
        if s and _covered(s.table, s.plain_columns, existing):
            f.detail += (" A matching index already exists, so check why it is not used: "
                         "stale statistics (ANALYZE), implicit casts or functions on the column.")
            f.suggestion = None
        elif s:
            unique.setdefault(s.sql, s)
    suggestions = list(unique.values())

    def superseder(s: IndexSuggestion) -> IndexSuggestion:
        for o in suggestions:
            if (o is not s and o.table == s.table and len(o.columns) > len(s.columns)
                    and o.plain_columns[:len(s.columns)] == s.plain_columns):
                return superseder(o)
        return s

    for f in findings:
        if f.suggestion:
            f.suggestion = superseder(f.suggestion)
    suggestions = list({s.sql: s for s in (superseder(s) for s in suggestions)}.values())
    rank = {"critical": 0, "warning": 1, "info": 2}
    findings.sort(key=lambda f: (rank[f.severity], f.node_id))
    return findings, suggestions
