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
let inserted = this.pg.boundRowsAs<Invoice>(sql, Json.encode(invoice));
console.log(inserted[0].amount);
let rows: List<Invoice> = this.pg.from(Tables.invoices).select(Tables.invoices.amount).many();
```

`Pg.scalar()` の戻り値は `double` です。十進の桁を保持するには上記の行取得 API を使います。`mise run aot-pg-isolated` で `numeric(36,10)` の往復と除算エラー時の rollback を確認できます。

[`tables.nx`](../../examples/pg/schema/tables.nx) · [ADR 0030](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0030-class-struct-object-namespace.md)

## 型付き取得と libpq

[Pg](../../stdlib/db/pg.nx) が [C ABI 宣言](pg-ffi.nx)を通して libpq を呼び出し、[PgRows](pg-rows.nx) が結果を読み取ります。接続のクライアントエンコーディングは UTF8 が必要です。読み取り結果はテキスト形式です。

| PostgreSQL | 行の型 |
|---|---|
| smallint、integer、bigint | int |
| real、double precision | double |
| numeric | decimal |
| boolean | boolean |
| text、varchar、char、timestamp、timestamptz | string |

列名、順序、型、列数は空の結果でも検査します。SQL の NULL を許すには `name?: string` と宣言します。必須列の NULL や一致しない列は PgError になります。文字列は UTF-8 を検査して所有化し、整数は借用した範囲から読み取ります。decimal は十進文字列から変換します。

`Fields.map<T>` は構造体の宣言順に変換式を展開します。型ごとの処理と OID の対応は PgRows にあります。アプリは結果のハンドルを保持せず、取得した List を通常の所有値として使用できます。

## HTTP 用の非同期 Pg

[web-pg](../../examples/web-pg/main.nx) は `async/pg` と `async/transactional` を使用します。従来の同期 Pg は既存プログラム用に残ります。同じアプリケーションで両方の Pg を import すると class 名が衝突します。

- `providePostgres(DatabaseConfig)` は設定クラスを PgPoolSettings の位置に注入します。設定は conninfo、limit、pending、timeout（接続取得の期限、ms）を提供します。
- `await this.pg.queryBound<ProbeRow>("SELECT $1::int AS id", "42")` で1個の値をバインドできます。結果は PgRows が列名と型を確認します。SQL は1文ずつ実行し、BEGIN、COMMIT、ROLLBACK は Transactional のフックに任せます。
- `@Transactional()` を付ける Controller には `async/transaction-interceptor` の TransactionInterceptor を注入します。単一のプールを共有し、処理中の同じ接続を別の要求には貸し出しません。取得待ちは先着順です。返却時に DISCARD ALL を送信し、次の SQL の前に必ず初期化の成功を確認します。確定中の通信障害では DB 側で確定したかを判断できないため、自動で再実行しません。

`mise run aot-web-pg-isolated` は1 ワーカーと 4 ワーカーについて専用の一時クラスタを起動し、接続の固定、失敗時のロールバック、飽和、切断時のキャンセル、停止後の接続数を確認します。
