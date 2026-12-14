# naxus-db-orm（路線 A・公式 ORM パッケージ）

スキーマ定義と列の型を提供します。スキーマはモジュール定数としてコンパイル時に確定します。

```nx
import { Schema } from 'packages/naxus-db-orm/schema.nx';

namespace Tables {
  const users = Schema.table("users", {
    id: Schema.integer(),
    name: Schema.text(),
  });
  const invoices = Schema.table("invoices", {
    amount: Schema.decimal(),
  });
}
```

[`Schema`](schema.nx) は DI や接続を必要としません。`integer()` と `text()` が返す [`ColumnDef<Value>`](column-def.nx) の集合 [`ColumnDefs<Row>`](column-defs.nx) から `Row` を `{ id: int, name: string }` と推論します。

[`PgTable<Name, Row>`](pg-table.nx) の `...Row: Column<Name, _>;` により、`users.id` は [`Column<"users", int>`](column.nx) になります。列の所属を決めるのは変数名ではなく、`table` に渡した名前のリテラルです。`select` の結果は選んだ列の順に並び、`List<UserRow>` を指定する場合はフィールド名・順序・型の一致が必要です。

接続とクエリは [`stdlib/db/`](../../stdlib/db/) の `Pg` / `PgQuery` が担当します。C への接続・SQL 実行の宣言は [`pg-ffi.nx`](pg-ffi.nx) に限ります。

## PostgreSQL の numeric

`Schema.decimal()` は PostgreSQL の `numeric` 列を Naxus の `decimal` に対応させます。列の精度と小数桁数は DB 側で指定します。`struct Invoice { amount: decimal; }` を定義し、`Tables` と `Invoice` を import したサービスでは次のように読み書きできます。

```nx
let invoice = new Invoice { amount: 9999999999999999.99m * 9999999999.99999999m };
let sql = "INSERT INTO invoices VALUES (($1::jsonb->>'amount')::numeric) RETURNING amount";
let inserted = Json.decode<List<Invoice>>(this.pg.boundRows(sql, Json.encode(invoice)));
if (Json.peekDecodeOk() == false) { return 1.0; }
console.log(inserted[0].amount);
let rows: List<Invoice> = this.pg.from(Tables.invoices).select(Tables.invoices.amount).many();
```

`Pg.scalar()` の戻り値は `double` です。十進の桁を保持するには上記の行取得 API を使います。`mise run aot-pg-isolated` で `numeric(36,10)` の往復と除算エラー時の rollback を確認できます。

[`tables.nx`](../../examples/pg/schema/tables.nx) · [ADR 0030](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0030-class-struct-object-namespace.md)
