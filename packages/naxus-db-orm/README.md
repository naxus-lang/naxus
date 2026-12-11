# naxus-db-orm（路線 A・公式 ORM パッケージ）

**スキーマ FFI** と列ブランド型の置き場。接続・クエリ API の正本は [`stdlib/db/`](../../stdlib/db/)（`Pg` / `PgQuery`）。

- スキーマ: `schema-ffi.nx` の `pgTable` / `integer` / `text`（例: `examples/pg/schema/users.nx`）。
- 列ブランド表層: `column.nx`（`Column<Table, Value>` — コンパイラが `select(...)` と連携）。
- スカラー SQL: `pg-ffi.nx` の `naxus_pg_ds_select`（例: `examples/pg-http/stats-service.nx`）。
- クエリ畳み込み: `sem/pg_query`（`pgTable` catalog）。

ADR: [naxus-docs `adr/compiler/0025`](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0025-generics-monomorph-route-a-orm.md)