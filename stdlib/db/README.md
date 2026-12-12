# DB（表層 .nx / 床 C）

Postgres MVP。`Pg` が接続ハンドルを所有し、アプリは FFI を直接呼びません。`PgQuery` は `from` ごとに作り、`select` で列を指定して同じ式の `many()` で完結させます。DI で共有したり、C にクラスを渡したりしません。

| 型 | import | 役割 |
|----|--------|------|
| **`Pg`** / **`PgQuery`** | `stdlib/db/pg` + `pg-query` | 接続 + `from` → 列 `select`…`many`（`List<Row>`）。数値 1 件の取得は `pg.scalar(sql)` |
| **`PgSettings`** | アプリ側 | `conninfo()` など |
| **`PgAdapter`** | アプリ側 | Nest 風 lifecycle（`open` / `close` → `Pg` に委譲）。bootstrap が `open`/`close` |
| **`*Service`** | — | `constructor(private pg: Pg)` + [`@Transactional()`](transactional.nx) |

例: [`../../examples/pg/`](../../examples/pg/)（ローカル確認: `mise run pg-init` → `mise run aot-pg`）— 床: [`../../runtime/naxus_pg.c`](../../runtime/naxus_pg.c) ほか JSON/List