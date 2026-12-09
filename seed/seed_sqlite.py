"""Create a demo SQLite DB (same shape as the PostgreSQL seed): python seed/seed_sqlite.py [path] [orders]"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from advisor.demo import create_demo_db  # noqa: E402

path = sys.argv[1] if len(sys.argv) > 1 else "demo.db"
n_orders = int(sys.argv[2]) if len(sys.argv) > 2 else 500_000
create_demo_db(path, n_orders)
print(f"{path}: {max(n_orders // 5, 1)} users, {n_orders} orders")
