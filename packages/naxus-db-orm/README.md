# naxus-db-orm（路線 A・公式 ORM パッケージ）

スキーマ定義と列の型を提供します。スキーマはモジュール定数としてコンパイル時に確定します。

```nx
import { Schema } from 'packages/naxus-db-orm/schema.nx';

let users = Schema.table("users", {
  id: Schema.integer(),
  name: Schema.text(),
});
```

[`Schema`](schema.nx) は DI や接続を必要としません。`integer()` と `text()` が返す [`ColumnDef<Value>`](column-def.nx) の集合 [`ColumnDefs<Row>`](column-defs.nx) から `Row` を `{ id: int, name: string }` と推論します。

[`PgTable<Name, Row>`](pg-table.nx) の `...Row: Column<Name, _>;` により、`users.id` は [`Column<"users", int>`](column.nx) になります。列の所属を決めるのは変数名ではなく、`table` に渡した名前のリテラルです。`select` の結果は選んだ列の順に並び、`List<UserRow>` を指定する場合はフィールド名・順序・型の一致が必要です。

接続とクエリは [`stdlib/db/`](../../stdlib/db/) の `Pg` / `PgQuery` が担当します。C への接続・SQL 実行の宣言は [`pg-ffi.nx`](pg-ffi.nx) に限ります。

例: [`users.nx`](../../examples/pg/schema/users.nx) · [ADR 0030](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0030-class-struct-object-namespace.md)