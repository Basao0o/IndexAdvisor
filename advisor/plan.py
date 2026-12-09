"""Model + parser for PostgreSQL ``EXPLAIN (ANALYZE, FORMAT JSON)`` output."""
from __future__ import annotations

import itertools
import json
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional


@dataclass
class PlanNode:
    id: int
    node_type: str
    relation: Optional[str] = None
    alias: Optional[str] = None
    index_name: Optional[str] = None
    startup_cost: float = 0.0
    total_cost: float = 0.0
    plan_rows: float = 0.0
    actual_rows: float = 0.0  # per loop
    loops: int = 1
    actual_total_time: float = 0.0  # ms, per loop
    time_divisor: int = 1  # >1 below Gather nodes (parallel workers run concurrently)
    filter: Optional[str] = None
    index_cond: Optional[str] = None
    recheck_cond: Optional[str] = None
    hash_cond: Optional[str] = None
    merge_cond: Optional[str] = None
    join_filter: Optional[str] = None
    sort_key: List[str] = field(default_factory=list)
    sort_method: Optional[str] = None
    sort_space_type: Optional[str] = None
    sort_space_used: int = 0
    rows_removed_by_filter: int = 0  # per loop
    hash_batches: int = 1
    shared_read: int = 0
    exclusive_time: float = 0.0
    time_share: float = 0.0
    children: List["PlanNode"] = field(default_factory=list)

    @property
    def total_time(self) -> float:
        """Wall-clock-ish inclusive time of the node in ms."""
        return self.actual_total_time * self.loops / max(self.time_divisor, 1)

    @property
    def total_actual_rows(self) -> float:
        return self.actual_rows * self.loops

    @property
    def rows_scanned(self) -> float:
        return (self.actual_rows + self.rows_removed_by_filter) * self.loops

    @property
    def name(self) -> str:
        return self.alias or self.relation or ""

    def walk(self) -> Iterator["PlanNode"]:
        yield self
        for c in self.children:
            yield from c.walk()

    def to_dict(self) -> Dict[str, Any]:
        details = []
        for label, value in (
            ("Index", self.index_name),
            ("Index Cond", self.index_cond),
            ("Recheck Cond", self.recheck_cond),
            ("Filter", self.filter),
            ("Rows Removed by Filter", self.rows_removed_by_filter * self.loops or None),
            ("Hash Cond", self.hash_cond),
            ("Merge Cond", self.merge_cond),
            ("Join Filter", self.join_filter),
            ("Sort Key", ", ".join(self.sort_key) or None),
            ("Sort Method", (f"{self.sort_method} ({self.sort_space_type} {self.sort_space_used}kB)"
                             if self.sort_method else None)),
            ("Hash Batches", self.hash_batches if self.hash_batches > 1 else None),
        ):
            if value not in (None, ""):
                details.append({"label": label, "value": str(value)})
        return {
            "id": self.id,
            "node_type": self.node_type,
            "relation": self.relation,
            "alias": self.alias,
            "total_cost": round(self.total_cost, 2),
            "plan_rows": round(self.plan_rows),
            "actual_rows": round(self.total_actual_rows),
            "loops": self.loops,
            "total_ms": round(self.total_time, 3),
            "exclusive_ms": round(self.exclusive_time, 3),
            "time_share": round(self.time_share, 4),
            "details": details,
            "children": [c.to_dict() for c in self.children],
        }


@dataclass
class ParsedPlan:
    root: PlanNode
    planning_ms: float
    execution_ms: float


def _parse_node(p: Dict[str, Any], counter: "itertools.count[int]",
                parent_type: Optional[str], divisor: int) -> PlanNode:
    loops = int(p.get("Actual Loops", 1) or 1)
    div = divisor
    if parent_type and parent_type.startswith("Gather"):
        div = max(loops, 1)
    node = PlanNode(
        id=next(counter),
        node_type=p.get("Node Type", "?"),
        relation=p.get("Relation Name"),
        alias=p.get("Alias"),
        index_name=p.get("Index Name"),
        startup_cost=p.get("Startup Cost", 0.0),
        total_cost=p.get("Total Cost", 0.0),
        plan_rows=p.get("Plan Rows", 0),
        actual_rows=p.get("Actual Rows", 0),
        loops=loops,
        actual_total_time=p.get("Actual Total Time", 0.0),
        time_divisor=div,
        filter=p.get("Filter"),
        index_cond=p.get("Index Cond"),
        recheck_cond=p.get("Recheck Cond"),
        hash_cond=p.get("Hash Cond"),
        merge_cond=p.get("Merge Cond"),
        join_filter=p.get("Join Filter"),
        sort_key=list(p.get("Sort Key", []) or []),
        sort_method=p.get("Sort Method"),
        sort_space_type=p.get("Sort Space Type"),
        sort_space_used=p.get("Sort Space Used", 0) or 0,
        rows_removed_by_filter=p.get("Rows Removed by Filter", 0) or 0,
        hash_batches=p.get("Hash Batches", 1) or 1,
        shared_read=p.get("Shared Read Blocks", 0) or 0,
    )
    node.children = [_parse_node(c, counter, node.node_type, div) for c in p.get("Plans", []) or []]
    return node


def parse_explain_json(data: Any) -> ParsedPlan:
    if isinstance(data, (str, bytes)):
        data = json.loads(data)
    top = data[0] if isinstance(data, list) else data
    root = _parse_node(top["Plan"], itertools.count(1), None, 1)
    total = max(root.total_time, 1e-9)
    for n in root.walk():
        n.exclusive_time = max(0.0, n.total_time - sum(c.total_time for c in n.children))
        n.time_share = n.exclusive_time / total
    return ParsedPlan(root, float(top.get("Planning Time", 0.0)), float(top.get("Execution Time", root.total_time)))
