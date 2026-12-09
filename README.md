# SQL Query & Index Advisor

A tool that takes a SQL query and a connection to PostgreSQL or SQLite, runs `EXPLAIN ANALYZE`, parses the execution plan, highlights bottlenecks, and generates ready-to-run `CREATE INDEX` statements. It ships with a **CLI** and a **web UI** (FastAPI + a single HTML file, no build step).

## Features

| Detector | Condition | Recommendation |
|---|---|---|
| **Seq Scan** | many rows read, filter selectivity ≤ 20% | index: equality columns first, then one range column |
| **Sort** | external merge (disk spill), top-N heapsort, or ≥ 15% of query time | index matching the `ORDER BY` (with equality filter columns in front), so the Sort node disappears |
| **Hash/Merge Join / Nested Loop** | one side of the join is read with a Seq Scan on the join key | index on the join key |
| **Hash spill** | `Hash Batches > 1` | raise `work_mem` |
| **Row misestimate** | actual/plan ≥ 50× | `ANALYZE` / extended statistics |

Also:
- **No noise**: respects existing indexes (`pg_index`), removes prefix duplicates (`(status)` is absorbed by `(status, created_at DESC)`), ignores small tables (`--min-rows`).
- **`--verify`**: creates the suggested indexes *inside a transaction*, re-runs the query, then does `ROLLBACK` — shows a real before/after without changing your database.
- **Safety**: single statement only; read-only transaction by default; `INSERT/UPDATE/DELETE` only with `--allow-dml` and always rolled back; 60 s `statement_timeout`.
- Node time is computed as *exclusive* time (minus children), correct for `loops` and parallel workers (`Gather`).

Usability:
- **Schema browser** (web UI sidebar): tables, columns, approximate row counts and existing indexes; click to insert names into the query.
- **"Why is this slow?"** on every finding: plain-language explanation, how to fix it and the trade-offs.
- **Actionable errors**: e.g. "Cannot connect to localhost:5433. Is PostgreSQL running?" or "no such table: orders — check the schema panel"; credentials are never echoed.

> SQLite has no `EXPLAIN ANALYZE`: the tool uses `EXPLAIN QUERY PLAN`, query-text analysis, and a real timing measurement instead.

## Run without Docker (30-second start)

The easiest way on macOS/Linux (creates `.venv`, installs dependencies, builds a 300k-row SQLite `demo.db` if no PostgreSQL is running, and opens the **native desktop window**):

```bash
./run.sh
```

Or manually in your Python environment:

```bash
python3 -m venv .venv && source .venv/bin/activate && pip install .
advisor                         # opens the native desktop UI (auto-uses local PG or creates demo.db)
advisor desktop --dsn sqlite:///my.db
advisor web                     # optional browser UI
advisor demo                    # prints two analyzed queries with before/after timings in CLI
```

## Quick start with Docker (PostgreSQL, 1.2M rows)

```bash
docker compose up -d --build        # db (seed: 200k users, 5k products, 1M orders) + app
open http://localhost:8000          # web UI
```
The first start seeds the data in ~30–60 s (`docker compose logs -f db`). To reseed: `docker compose down -v`.

## CLI

```bash
python -m advisor --verify "SELECT id FROM orders WHERE status='refunded' AND created_at > now() - interval '90 days'"
python -m advisor --dsn sqlite:///demo.db -f query.sql --json
```
Options: `--dsn` (or `DATABASE_URL`), `--verify`, `--allow-dml`, `--min-rows`, `--json`, `-f FILE`.

SQLite demo: `python seed/seed_sqlite.py demo.db` (500k orders).

Web UI directly with Uvicorn: `uvicorn advisor.api:app --reload`.

## Example

```
Bottlenecks
  [CRITICAL] Seq Scan on large table orders
      Scanned 1 000 000 rows, kept 5 012 (0.50%), discarded 994 988 by filter ...
Suggested indexes
  CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_orders_status ON orders (status);
Verification: 118 ms → 2.1 ms
```

## Project structure

```
advisor/plan.py            plan node model + EXPLAIN JSON parser (exclusive time, loops, Gather)
advisor/analyzer.py        detectors, column extraction from Filter/Cond, index generator
advisor/pg.py              EXPLAIN ANALYZE, index catalog lookup, in-transaction verify
advisor/sqlite_backend.py  EXPLAIN QUERY PLAN + heuristics
advisor/api.py, cli.py     FastAPI and CLI;  static/index.html — UI
seed/                      01_seed.sql (PG), seed_sqlite.py
tests/                     pytest (plan fixtures + SQLite end-to-end)
```

## Security

The tool executes the queries you give it and accepts a DSN from the UI. Run it locally (compose binds to `127.0.0.1` only); for shared access set `ALLOW_CUSTOM_DSN=0` and use a dedicated read-only role in `DATABASE_URL`.

## Limitations

- Column extraction is regex-based over the `Filter`/`Cond` text, not a full SQL parser; expressions (`lower(email)`), `LIKE`, and `<>` are skipped (they need expression/partial indexes).
- Recommendations are a starting point: check them with `--verify` and weigh the write overhead and disk cost of each index.

## Tests

```bash
pytest -q                                   # unit + SQLite + API tests (PostgreSQL tests are skipped)

docker compose up -d db                     # PostgreSQL integration tests (they create/drop their own table)
TEST_DATABASE_URL=postgresql://advisor:advisor@localhost:5433/shop pytest -v
```
GitHub Actions ([ci.yml](.github/workflows/ci.yml)) runs everything against a real PostgreSQL 16 service container.

## License

MIT — see [LICENSE](LICENSE).

