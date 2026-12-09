"""CLI:  python -m advisor "SELECT ..." --dsn postgresql://... [--verify] [--json]
       python -m advisor demo [--web]      (self-contained demo, no Docker needed)"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Optional

from .errors import friendly_error
from .service import analyze_query

C = {"critical": "\033[1;31m", "warning": "\033[1;33m", "info": "\033[36m",
     "dim": "\033[2m", "b": "\033[1m", "g": "\033[32m", "0": "\033[0m"}


def _tree(n: dict, prefix: str = "", last: bool = True, root: bool = True) -> None:
    label = n["node_type"] + (f" on {n['relation']}" if n.get("relation") else "")
    share = n.get("time_share", 0)
    hot = C["critical"] if share >= 0.3 else C["warning"] if share >= 0.1 else ""
    stats = (f"  {C['dim']}rows={n['actual_rows']} excl={n['exclusive_ms']}ms ({share:.0%}){C['0']}"
             if n.get("total_ms") else "")
    branch = "" if root else ("└─ " if last else "├─ ")
    print(f"{prefix}{branch}{hot}{label}{C['0']}{stats}")
    kids = n["children"]
    for i, c in enumerate(kids):
        _tree(c, prefix + ("" if root else ("   " if last else "│  ")), i == len(kids) - 1, False)


def print_report(r: dict) -> None:
    s = r["summary"]
    print(f"{C['b']}Execution plan{C['0']} ({r['dialect']}) — execution {s['execution_ms']} ms"
          + (f", planning {s['planning_ms']} ms" if s["planning_ms"] is not None else "") + f", {s['rows']} rows\n")
    _tree(r["plan"])
    print(f"\n{C['b']}Bottlenecks{C['0']}")
    if not r["findings"]:
        print(f"  {C['g']}none found{C['0']}")
    for f in r["findings"]:
        print(f"  {C[f['severity']]}[{f['severity'].upper()}]{C['0']} {f['title']}\n      {f['detail']}")
    if r["suggestions"]:
        print(f"\n{C['b']}Suggested indexes{C['0']}")
        for sg in r["suggestions"]:
            print(f"  {C['g']}{sg['sql']}{C['0']}\n  {C['dim']}-- {sg['reason']}{C['0']}")
    v = r["verification"]
    if v:
        print(f"\n{C['b']}Verification{C['0']}: {v['before_ms']} ms → {v['after_ms']} ms "
              f"({C['g']}{v['speedup']}x faster{C['0']}), used: {', '.join(v['indexes_used']) or 'none'}")
        print(f"  {C['dim']}{v['note']}{C['0']}")


def _pg_reachable(host: str = "127.0.0.1", port: int = 5433) -> bool:
    import socket
    try:
        with socket.create_connection((host, port), timeout=0.2):
            return True
    except OSError:
        return False


def _resolve_dsn(explicit: Optional[str] = None) -> str:
    from .demo import ensure_demo_db
    dsn = explicit or os.environ.get("DATABASE_URL")
    if dsn:
        return dsn
    return "postgresql://advisor:advisor@localhost:5433/shop" if _pg_reachable() else ensure_demo_db()


def _desktop(argv) -> int:
    from .desktop import launch_desktop
    ap = argparse.ArgumentParser(prog="advisor desktop", description="Open the native desktop UI (auto-uses demo.db if no DB is running)")
    ap.add_argument("--dsn", help="postgresql://... or sqlite:///path/to.db (defaults to DATABASE_URL, local PG, or demo.db)")
    a = ap.parse_args(argv)
    return launch_desktop(_resolve_dsn(a.dsn))


def _web(argv) -> int:
    from .demo import serve_web
    ap = argparse.ArgumentParser(prog="advisor web", description="Start the web UI (auto-uses demo.db if no DB is running)")
    ap.add_argument("--dsn", help="postgresql://... or sqlite:///path/to.db (defaults to DATABASE_URL, local PG, or demo.db)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--no-browser", action="store_true", help="do not open the browser automatically")
    a = ap.parse_args(argv)
    return serve_web(_resolve_dsn(a.dsn), host=a.host, port=a.port, open_browser=not a.no_browser)


def _demo(argv) -> int:
    from .demo import run_demo
    ap = argparse.ArgumentParser(prog="advisor demo", description="Run a self-contained demo on a generated SQLite DB")
    ap.add_argument("--web", action="store_true", help="open the web UI on the demo data instead of printing reports")
    ap.add_argument("--path", default="demo.db", help="demo database file (default demo.db)")
    ap.add_argument("--orders", type=int, default=300_000, help="number of orders to generate (default 300000)")
    ap.add_argument("--port", type=int, default=8000)
    a = ap.parse_args(argv)
    return run_demo(a.path, a.orders, a.web, a.port)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv and sys.stdin.isatty():
        return _desktop([])
    if argv and argv[0] == "desktop":
        return _desktop(argv[1:])
    if argv and argv[0] == "demo":
        return _demo(argv[1:])
    if argv and argv[0] == "web":
        return _web(argv[1:])

    ap = argparse.ArgumentParser(prog="advisor", description="SQL query & index advisor "
                                 "(run `advisor demo` for a 30-second tour)")
    ap.add_argument("sql", nargs="?", help="SQL query (or use --file / stdin)")
    ap.add_argument("-f", "--file", help="read the query from a file")
    ap.add_argument("--dsn", default=os.environ.get("DATABASE_URL", "postgresql://advisor:advisor@localhost:5433/shop"),
                    help="postgresql://user:pass@host:port/db  or  sqlite:///path/to.db")
    ap.add_argument("--verify", action="store_true", help="create suggested indexes in a rolled-back transaction and re-time the query")
    ap.add_argument("--allow-dml", action="store_true", help="allow INSERT/UPDATE/DELETE (PostgreSQL; always rolled back)")
    ap.add_argument("--min-rows", type=int, default=10_000, help="ignore tables/nodes smaller than this (default 10000)")
    ap.add_argument("--json", action="store_true", help="print the raw report as JSON")
    a = ap.parse_args(argv)

    try:
        sql = open(a.file).read() if a.file else a.sql or (sys.stdin.read() if not sys.stdin.isatty() else "")
        r = analyze_query(a.dsn, sql, a.verify, a.allow_dml, a.min_rows)
    except Exception as e:
        print(f"error: {friendly_error(e, a.dsn)}", file=sys.stderr)
        return 1
    if a.json:
        print(json.dumps(r, indent=2, default=str))
    else:
        print_report(r)
    return 0


if __name__ == "__main__":
    sys.exit(main())
