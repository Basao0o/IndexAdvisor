"""Create a demo SQLite DB (same shape as the PostgreSQL seed): python seed/seed_sqlite.py [path] [orders]"""
import random
import sqlite3
import sys
from datetime import datetime, timedelta

path = sys.argv[1] if len(sys.argv) > 1 else "demo.db"
n_orders = int(sys.argv[2]) if len(sys.argv) > 2 else 500_000
n_users = max(n_orders // 5, 1)
random.seed(42)
now = datetime(2026, 1, 1)

conn = sqlite3.connect(path)
conn.executescript("""
DROP TABLE IF EXISTS orders; DROP TABLE IF EXISTS users;
CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT NOT NULL, country TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE orders (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, status TEXT NOT NULL,
                     amount REAL NOT NULL, created_at TEXT NOT NULL);
""")
countries = ["UA", "PL", "DE", "US", "GB", "FR"]
conn.executemany("INSERT INTO users VALUES (?,?,?,?)",
                 ((i, f"user{i}@example.com", random.choice(countries),
                   (now - timedelta(days=random.random() * 1500)).isoformat()) for i in range(1, n_users + 1)))


def status():
    r = random.random()
    return "paid" if r < .6 else "shipped" if r < .85 else "pending" if r < .95 else "cancelled" if r < .995 else "refunded"


conn.executemany("INSERT INTO orders VALUES (?,?,?,?,?)",
                 ((i, random.randint(1, n_users), status(), round(random.random() * 1000, 2),
                   (now - timedelta(days=random.random() * 1000)).isoformat()) for i in range(1, n_orders + 1)))
conn.commit()
conn.execute("ANALYZE")
print(f"{path}: {n_users} users, {n_orders} orders")
