-- examples/pg（PgSettings: user=postgres dbname=postgres）向けスキーマ
CREATE TABLE IF NOT EXISTS users (
  id integer PRIMARY KEY,
  name text NOT NULL
);

TRUNCATE TABLE users;
INSERT INTO users (id, name) VALUES (1, 'alice');