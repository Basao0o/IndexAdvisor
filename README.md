# SQL Query & Index Advisor

Інструмент приймає SQL-запит + підключення до PostgreSQL або SQLite, виконує `EXPLAIN ANALYZE`, розбирає план, підсвічує вузькі місця й генерує готовий `CREATE INDEX`. Є **CLI** і **веб-UI** (FastAPI + один HTML-файл без білду).

## Що вміє

| Детектор | Умова | Рекомендація |
|---|---|---|
| **Seq Scan** | багато прочитаних рядків, селективність фільтра ≤ 20 % | індекс: equality-колонки → одна range-колонка |
| **Sort** | external merge (spill на диск), top-N heapsort, або ≥ 15 % часу | індекс у порядку `ORDER BY` (+ equality-фільтр попереду), Sort зникає |
| **Hash/Merge Join / Nested Loop** | Seq Scan однієї зі сторін join за ключем | індекс на join-ключ |
| **Hash spill** | `Hash Batches > 1` | підняти `work_mem` |
| **Хибна оцінка рядків** | actual/plan ≥ 50× | `ANALYZE` / extended statistics |

Додатково:
- **Не пропонує зайвого**: враховує існуючі індекси (`pg_index`), прибирає префікс-дублікати (`(status)` поглинається `(status, created_at DESC)`), ігнорує маленькі таблиці (`--min-rows`).
- **`--verify`**: створює запропоновані індекси *всередині транзакції*, перезапускає запит і робить `ROLLBACK` — показує реальне «до/після» без змін у БД.
- **Безпека**: один statement; за замовчуванням read-only транзакція; `INSERT/UPDATE/DELETE` лише з `--allow-dml` і завжди відкочуються; `statement_timeout` 60 с.
- Час вузлів рахується як *exclusive* (мінус діти), коректно для `loops` та паралельних воркерів (`Gather`).

> SQLite не має `EXPLAIN ANALYZE`: використовується `EXPLAIN QUERY PLAN` + аналіз тексту запиту + реальний замір часу.

## Швидкий старт (PostgreSQL, 1.2M рядків)

```bash
docker compose up -d --build        # db (seed: 200k users, 5k products, 1M orders) + app
open http://localhost:8000          # веб-UI
```
Перший старт БД заливає дані ~30–60 с (`docker compose logs -f db`). Перескидати: `docker compose down -v`.

## CLI

```bash
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt

python -m advisor --verify "SELECT id FROM orders WHERE status='refunded' AND created_at > now() - interval '90 days'"
python -m advisor --dsn sqlite:///demo.db -f query.sql --json
```
Опції: `--dsn` (або `DATABASE_URL`), `--verify`, `--allow-dml`, `--min-rows`, `--json`, `-f FILE`.

SQLite-демо: `python seed/seed_sqlite.py demo.db` (500k замовлень).

Локальний веб-UI без Docker: `uvicorn advisor.api:app --reload`.

## Приклад

```
Bottlenecks
  [CRITICAL] Seq Scan on large table orders
      Scanned 1 000 000 rows, kept 5 012 (0.50%), discarded 994 988 by filter ...
Suggested indexes
  CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_orders_status ON orders (status);
Verification: 118 ms → 2.1 ms
```

## Структура

```
advisor/plan.py            модель вузла плану + парсер EXPLAIN JSON (exclusive time, loops, Gather)
advisor/analyzer.py        детектори, витяг колонок з Filter/Cond, генератор індексів
advisor/pg.py              EXPLAIN ANALYZE, каталог індексів, verify у транзакції
advisor/sqlite_backend.py  EXPLAIN QUERY PLAN + евристики
advisor/api.py, cli.py     FastAPI та CLI;  static/index.html — UI
seed/                      01_seed.sql (PG), seed_sqlite.py
tests/                     pytest (фікстури плану + SQLite end-to-end)
```

## Безпека

Інструмент виконує запити, які ви йому даєте, і приймає DSN з UI. Запускайте локально (compose слухає лише `127.0.0.1`); для спільного доступу задайте `ALLOW_CUSTOM_DSN=0` і використовуйте окрему read-only роль у `DATABASE_URL`.

## Обмеження

- Витяг колонок — regex по тексту `Filter`/`Cond`, а не повний SQL-парсер; вирази (`lower(email)`), `LIKE`, `<>` пропускаються (потрібні expression/partial-індекси).
- Рекомендація — відправна точка: перевіряйте `--verify` і вартість запису/місця під індекс.

## Тести

```bash
pytest -q
```
