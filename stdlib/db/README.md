# DB（表層 .nx / 床 C）

DI が管理する `class Pg` が接続ハンドルを所有し、アプリは FFI を直接呼びません。`from<Name, Row>` ごとに `object PgQuery<Name, Row>` を作り、`select` で列を指定して同じ式の `many()` で完結させます。クエリは `Pg` 自体を借り、接続ハンドルは保持も解放もしません。

| 型 | import | 役割 |
|----|--------|------|
| **`Pg`** / **`PgQuery`** | `stdlib/db/pg` + `pg-query` | 接続 + `from` → 列 `select`…`many`（`List<Row>`）。数値 1 件の取得は `pg.scalar(sql)` |
| **`PgSettings`** | アプリ側 | `conninfo()` など |
| **`PgAdapter`** | アプリ側 | Nest 風 lifecycle（`open` / `close` → `Pg` に委譲）。bootstrap が `open`/`close` |
| **`*Service`** | — | `constructor(private pg: Pg)` + [`@Transactional()`](transactional.nx) |

例: [`../../examples/pg/`](../../examples/pg/) · [スキーマ定義](../../packages/naxus-db-orm/) · [C ランタイム](../../runtime/naxus_pg.c)

現コンパイラは同じ式を SQL と選択列の匿名行型に変換するため、`PgQuery` 自体は実行時に確保しません。識別子の引用は [`pg-query.nx`](pg-query.nx) の文字列式が行い、コンパイラは定数の連結と列名の結合だけをします。行の JSON は [`pg.nx`](pg.nx) が extern のバッファを `string` にしてからデコードします。コンパイラはその関数名を持ちません。途中の `PgQuery` は保存できません。`@Transactional()` の開始と終了は、その定義が名指す `Pg` のメソッドです。

結果の `List` は独立した所有値です。使い捨てなら式の終了時、`let rows = …many();` なら所有者のスコープ終了時に、各行と文字列を含めて自動解放します。`mise run nx-pg` は DB に接続せずコンパイルできます。