# CQRS を機能単位で選ぶ

機能ごとにコードをまとめる VSA を前提に、読み取りと更新をどこまで分離するか選べます。数値の設定や実行時のコンテナはありません。

| 段階 | 選び方 | 実行例 |
|---|---|---|
| 1 | 通常のコンストラクタ DI を使います。 | [cqrs-basic](../../examples/cqrs-basic/main.nx) |
| 2 | 読み取り側と更新側に役割を付けます。Handler を直接注入する方法と Bus を併用できます。 | [cqrs](../../examples/cqrs/main.nx) |
| 3 | App に [@StrictLayers()](strict-layers.nx) を付け、役割を付けたクラス間の順序も検査します。 | [cqrs-strict](../../examples/cqrs-strict/main.nx) |

## Handler を追加する

メッセージは struct、Handler は DI class です。次の例は [query-bus.nx](../../examples/cqrs/query-bus.nx) です。

```nx
import * from './queries';
import { Queries } from 'packages/naxus-cqrs/queries';

@Queries()
class QueryBus {}
```

[GetUserHandler](../../examples/cqrs/queries/get-user-handler.nx) を見ると、`@QueryHandler()` と `handle(query: GetUser): string` があります。この 1 ファイルから Bus に注入先と `execute(query: GetUser): string` が生成されます。呼び出し先はコンパイル時に確定し、直接 DI と Bus で同じスコープの Handler を共有します。

- [@Queries()](queries.nx) は直接 import した QueryHandler を選びます。[@Commands()](commands.nx) も同様です。フォルダ直下の .nx ファイルはファイル名順に読み込みます。サブフォルダや別ファイルの import 先は自動登録しません。
- 引数は具体的な struct 1 個です。戻り値がないときは `: void` を明記します。該当する Handler がない呼び出し、同じ Bus での引数型の重複、手書きメソッドとの競合はコンパイルエラーになります。
- 別の規則が必要な場合は [queries.nx](queries.nx) の絞り込みと転送メソッド名を変更した独自デコレータを定義できます。

## 依存制約

`@Query()` とその派生ロールは Query と Shared、`@Command()` とその派生ロールは Command と CommandStore と Shared に依存できます。共通の Logger などには `@Shared()` が必要で、その依存先も Shared に限ります。規則を付けた側から無指定の依存先へ渡るとエラーになります。App は接続や入口の組み立てを担当できます。

標準の厳格な規則では Controller から Handler を直接呼ぶか、Bus 経由で呼びます。Controller では実際に入口で使う Interceptor も注入できます。Handler → Service → Repository → Store の各段階で次の依存先を最低 1 件要求します。共通の Shared だけでは要件を満たしません。独自の App デコレータでは、例えば次のように一部だけを検査できます。

```nx
import { QueryHandler } from 'packages/naxus-cqrs/query-handler';
import { QueryRepository } from 'packages/naxus-cqrs/query-repository';
import { Shared } from 'packages/naxus-cqrs/shared';

@decorator()
class QueryPolicy {
  compose(target: ClassRef) {
    target.classesWith(QueryHandler).allowDependencies(QueryRepository, Shared);
    target.classesWith(QueryHandler).requireDependency(QueryRepository);
  }
}
```

複数の規則はすべて適用します。上の例で Service を省く場合は App に `@QueryPolicy()` だけを指定します。

## PostgreSQL

[QueryDb](pg/query-db.nx) は `@Shared() class QuerySettings` の `conninfo()` で専用の接続を開きます。対象は public スキーマです。対象テーブルの SELECT 権限だけを持つ専用ロールを用意してください。起動時にスーパーユーザーと public のテーブル等に更新権限があるロールを拒否し、既定のトランザクションを読み取り専用にします。接続に失敗すると起動を中止します。

[記事の参照例](../../examples/cqrs-strict/article-query-repository.nx) では `db.from(articles).select(articles.id).many()` で型付きの行を取得します。`count(table)` は失敗時に -1 を返します。列名とテーブル名は個別に引用します。

[CommandDb](pg/command-db.nx) は既存の Pg を共有します。HTTP ルートまたは CLI の [App.run](../../examples/cqrs-strict/main.nx) に `@Transactional()` を付けると、その入口で実行した複数の Command をまとめて確定または取り消せます。Query は別接続なので未確定の更新は見えません。更新直後の値が必要な場合は Command の戻り値を使います。

DI 検査は依存の宣言を対象にします。独自のドライバー、外部関数や DB の権限設定は別途確認が必要です。`@CommandStore(Pg)` は指定したドライバーを注入するための境界です。

[HTTP 版の Controller](../../examples/cqrs-strict/http/article-controller.nx) は参照用 Handler を直接注入し、更新は CommandBus 経由で呼び出します。`POST /articles/pair` の本文が `reject` なら 2 件目の更新で例外が発生し、2 件とも取り消して 409 を返します。正常時は 2 件確定して 201 を返します。`GET /articles/status` は専用の読み取り接続から状態を確認します。

## 記事の作成と更新

[サンプルのテーブル定義](../../examples/cqrs-strict/schema.sql) では、DB が ID、作成日時、更新日時、バージョンの初期値を設定します。[Command Repository](../../examples/cqrs-strict/article-command-repository.nx) は入力を JSON に変換し、SQL の $1 にバインドします。作成・更新の RETURNING が返した行を Article として Controller に渡します。戻り行が不要な処理には CommandDb.execute(sql) が使えます。

| HTTP | 入出力 |
|---|---|
| POST /articles | slug、title、description、body を受け取り、作成した記事を 201 で返します。 |
| POST /articles/update | 同じ項目と version を受け取り、slug と version が一致する行を更新します。一致しない場合は 409 です。 |
| GET /articles/:slug | 記事を返します。該当しなければ 404 です。 |
| GET /articles | 一覧を JSON 配列で返します。 |

入力のデコード失敗は 400、DB エラーは 500 です。この記事例は RealWorld の一部を使った言語機能の検証用です。

## 検証

リポジトリ直下で `mise run aot-cqrs` と `mise run aot-pg-isolated` を実行します。後者は一時 PostgreSQL 上でテーブルと 2 ロールを作り、テスト用にコピーした設定だけを書き換えます。既存 DB は使いません。

## PostgreSQL の読み書き

CommandDb.returningAs<T> はパラメーターを 1 個バインドし、RETURNING を直接 List<T> にします。QueryDb は読み取り専用の別接続を所有し、スーパーユーザーと public の表または列に書き込み権限を持つロールを拒否します。接続検査に失敗した場合は起動に失敗します。

QueryRows.many()、QueryDb.rowsAs<T>、whereEqualAs<T> は行を直接取得します。動的な識別子は個別に引用し、比較値は $1 にバインドします。既存の rows、whereEqual、returning は JSON 文字列を返します。入力の Json.encode と HTTP 応答の JSON 化は引き続き利用できます。
