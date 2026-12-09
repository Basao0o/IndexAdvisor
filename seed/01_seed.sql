-- Demo dataset: 200k users + 5k products + 1M orders (1.2M rows).
-- Deliberately has ONLY primary-key indexes so the advisor has something to find.
CREATE TABLE users (
    id         bigint PRIMARY KEY,
    email      text        NOT NULL,
    country    text        NOT NULL,
    is_active  boolean     NOT NULL,
    created_at timestamptz NOT NULL
);

CREATE TABLE products (
    id       bigint PRIMARY KEY,
    name     text           NOT NULL,
    category text           NOT NULL,
    price    numeric(10, 2) NOT NULL
);

CREATE TABLE orders (
    id         bigint PRIMARY KEY,
    user_id    bigint         NOT NULL,   -- no FK index on purpose
    product_id bigint         NOT NULL,
    status     text           NOT NULL,
    amount     numeric(10, 2) NOT NULL,
    created_at timestamptz    NOT NULL
);

INSERT INTO users
SELECT g,
       'user' || g || '@example.com',
       (ARRAY['UA','PL','DE','US','GB','FR','CZ','ES'])[1 + floor(random() * 8)::int],
       random() > 0.1,
       now() - random() * interval '1500 days'
FROM generate_series(1, 200000) g;

INSERT INTO products
SELECT g,
       'Product ' || g,
       (ARRAY['books','toys','tools','food','tech','garden'])[1 + floor(random() * 6)::int],
       round((random() * 500 + 1)::numeric, 2)
FROM generate_series(1, 5000) g;

INSERT INTO orders
SELECT g,
       1 + floor(random() * 200000)::bigint,
       1 + floor(random() * 5000)::bigint,
       CASE WHEN r < 0.60  THEN 'paid'
            WHEN r < 0.85  THEN 'shipped'
            WHEN r < 0.95  THEN 'pending'
            WHEN r < 0.995 THEN 'cancelled'
            ELSE 'refunded' END,
       round((random() * 1000 + 1)::numeric, 2),
       now() - random() * interval '1000 days'
FROM (SELECT g, random() AS r FROM generate_series(1, 1000000) g) s;

ANALYZE;
