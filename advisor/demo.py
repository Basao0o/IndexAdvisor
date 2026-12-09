"""Self-contained demo: builds a SQLite database and shows the advisor in action (no Docker needed)."""
from __future__ import annotations

import os
import random
import sqlite3
import sys
import threading
import webbrowser
from datetime import datetime, timedelta

DEMO_QUERIES = [
    ("Filter on an unindexed column",
     "SELECT id, amount FROM orders WHERE status = 'refunded' AND created_at > '2025-06-01'"),
    ("Join + ORDER BY ... LIMIT",
     "SELECT u.email, o.amount FROM orders o JOIN users u ON u.id = o.user_id "
     "WHERE o.status = 'refunded' ORDER BY o.created_at DESC LIMIT 20"),
]


def create_demo_db(path: str, n_orders: int = 300_000) -> str:
    """Create users/orders tables with only primary-key indexes. Returns a sqlite DSN."""
    n_users = max(n_orders // 5, 1)
    rnd = random.Random(42)
    now = datetime(2026, 1, 1)
    if os.path.exists(path):
        os.remove(path)
    conn = sqlite3.connect(path)
    conn.executescript("""
    CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT NOT NULL, country TEXT NOT NULL, created_at TEXT NOT NULL);
    CREATE TABLE orders (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, status TEXT NOT NULL,
                         amount REAL NOT NULL, created_at TEXT NOT NULL);
    """)
    countries = ["UA", "PL", "DE", "US", "GB", "FR"]
    conn.executemany("INSERT INTO users VALUES (?,?,?,?)",
                     ((i, f"user{i}@example.com", rnd.choice(countries),
                       (now - timedelta(days=rnd.random() * 1500)).isoformat()) for i in range(1, n_users + 1)))

    def status() -> str:
        r = rnd.random()
        return ("paid" if r < .6 else "shipped" if r < .85 else "pending" if r < .95
                else "cancelled" if r < .995 else "refunded")

    conn.executemany("INSERT INTO orders VALUES (?,?,?,?,?)",
                     ((i, rnd.randint(1, n_users), status(), round(rnd.random() * 1000, 2),
                       (now - timedelta(days=rnd.random() * 1000)).isoformat()) for i in range(1, n_orders + 1)))
    conn.commit()
    conn.execute("ANALYZE")
    conn.close()
    return "sqlite:///" + os.path.abspath(path)


def ensure_demo_db(path: str = "demo.db", n_orders: int = 300_000) -> str:
    """Return a sqlite DSN for ``path``, creating the demo database if it does not exist yet."""
    if path == "demo.db" and getattr(sys, "frozen", False):
        app_dir = os.path.expanduser("~/Library/Application Support/SQL Query & Index Advisor")
        os.makedirs(app_dir, exist_ok=True)
        path = os.path.join(app_dir, "demo.db")
    if not os.path.exists(path):
        print(f"Creating demo database {path} ({n_orders:,} orders)…")
        return create_demo_db(path, n_orders)
    print(f"Using existing demo database {path}")
    return "sqlite:///" + os.path.abspath(path)


def serve_web(dsn: str, host: str = "127.0.0.1", port: int = 8000, open_browser: bool = True) -> int:
    """Start the FastAPI web UI pointed at ``dsn`` and optionally open the browser."""
    os.environ["DATABASE_URL"] = dsn
    import uvicorn
    url = f"http://{host}:{port}"
    print(f"\nWeb UI running at {url} (DSN: {dsn}) — press Ctrl+C to stop.")
    if open_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    from .api import app
    uvicorn.run(app, host=host, port=port, log_level="warning")
    return 0


def run_demo(path: str = "demo.db", n_orders: int = 300_000, web: bool = False, port: int = 8000) -> int:
    from .cli import print_report  # local import: cli imports this module
    from .service import analyze_query

    dsn = ensure_demo_db(path, n_orders)
    if web:
        return serve_web(dsn, port=port)

    for title, sql in DEMO_QUERIES:
        print(f"\n{'=' * 78}\n{title}\n  {sql}\n{'=' * 78}")
        print_report(analyze_query(dsn, sql, verify=True))
    print("\nTry the web UI with the same data:  python -m advisor demo --web")
    return 0
