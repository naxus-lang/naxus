# naxus-db-orm（路線 A・公式 ORM パッケージ）

**スキーマ FFI** と列ブランド型の置き場。接続・クエリ API の正本は [`stdlib/db/`](../../stdlib/db/)（`Pg` / `PgQuery`）。

- スキーマ: `schema-ffi.nx` の `pgTable` / `integer` / `text`（例: `examples/pg/schema/users.nx`）。
- 列ブランド表層: `column.nx`（`Column<Table, Value>` — コンパイラが `select(...)` と連携）。
- 接続・SQL 実行: `pg-ffi.nx` は libpq の不透明ハンドルを扱う `extern` 宣言。アプリからのスカラー SQL は `Pg.scalar(sql)`（例: `examples/pg-http/stats-service.nx`）。
- クエリ畳み込み: `sem/pg_query` が `pgTable` の列情報と `stdlib/db/pg-query.nx` の式から SQL をコンパイル時に確定します。C は SQL と接続ハンドルを受け取り、JSON を返します。

ADR: [naxus-docs `adr/compiler/0025`](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0025-generics-monomorph-route-a-orm.md)