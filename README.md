# naxus-compiler

[naxus-lang](https://github.com/naxus-lang) の **コンパイラリポジトリ**です。実行ファイル名は `naxus`。

**設計・ADR・用語集**は別リポジトリ [**naxus-docs**](https://github.com/naxus-lang/naxus-docs) が正本です（[`docs/README.md`](docs/README.md)）。

LLVM 上で動く小さな言語のコンパイラです。**表面構文は TypeScript / JavaScript に近い**ほうを目指しています（Kaleidoscope のチュートリアル実装をベースに IR を生成）。

**naxus 本体（Rust）は LLVM にリンクしません。** `.nx` からテキストの LLVM IR（`.ll`）を出し、実行は mise 入りの `lli` / `clang` などに任せます。

## 前提

- [mise](https://mise.jdx.dev/) がインストール済みであること
- 開発環境: **macOS Apple Silicon**（LLVM バイナリはこのプラットフォーム向けに pin）

## ツールチェーン（バージョン固定）

| ツール | バージョン | 用途 |
|--------|------------|------|
| Rust | 1.88.0 | naxus コンパイラのビルド |
| LLVM | 20.1.8 | `lli` / `clang` で `.ll` を実行・リンク（将来） |

[`mise.toml`](mise.toml) と [`mise.lock`](mise.lock) で固定しています。

## セットアップ

```sh
mise trust    # 初回のみ
mise install
mise run doctor
```

## 開発フロー

### いつ何をするか

| 触っているもの | やること |
|----------------|----------|
| **`.nx` だけ**（`examples/` など） | `mise run nx` → 必要なら `mise run aot` |
| **コンパイラ（Rust）** | `mise run check` または `mise run check-all` → `mise run build` → `mise run test-nx` / `mise run aot` |
| **DI 配置を確認** | `mise run graph`（`--di-stack` を試す前に） |

`mise run nx` / `graph` / `test-nx` は **`target/debug/naxus` を直叩き**します。実行ファイルが無ければ自動で `cargo build` します。コンパイラ本体の変更のたびに `cargo run` で再コンパイルし直す必要はありません。

**おすすめの一周（サンプル）**

```sh
mise run build          # コンパイラを変えたあと
mise run nx             # examples/main.nx → out/examples/main.ll
mise run aot            # nx + clang + runtime → ./out/examples/main（exit 0、stdout に naxus）
```

`console.log` を使う例はランタイムリンクが必要なので **AOT（`mise run aot`）を推奨**します。`mise run lli` は `console` 未使用の IR 向けのスモーク用途です。

### コンパイラのビルド（速い）

```sh
mise run check          # 構文クレートのみ（秒未満）
mise run check-all      # コンパイラ全体（LLVM リンクなし）
mise run build          # naxus 実行ファイル
cargo test -p naxus-syntax --test errors   # 診断メッセージの回帰（tests/errors.rs）
```

**`cargo clean` は通常不要**です。字句・構文だけ触るときは `mise run check` で十分速いです。

## `.nx` をコンパイルする

| 場所 | 役割 |
|------|------|
| [`examples/`](examples/) | サンプルなどの `.nx` ソース |
| `out/` | コンパイル結果の `.ll`（`-o` 未指定時は入力パスをミラー。git 無視） |

**規約**

- **エントリは常に `main.nx`**。中身は `class App` のみ（`run()` が起動点）。
- **1 ファイル 1 クラス**。ファイル名は kebab-case（例: `sum-service.nx`）、クラス名は PascalCase（`SumService`）。
- 依存は **`import { SumService } from './sum-service.nx';`**。コンパイラは import をたどって読み込む。
- **コンパイル時 DI**: `App` と子スコープの入口から必要なクラスをコンストラクタの型で決定し、循環はコンパイルエラー。ランタイム DI コンテナはありません。
- **DI スコープ**: 無指定はアプリ共有です。`@Scoped(HttpRequestScope)` のクラスには、同じスコープまたはアプリ共有の依存を注入できます。逆向き・兄弟間の直接注入は[ビルドエラー](examples/di-scopes/invalid/main.nx)です。`AppScope` を注入し、`this.appScope.withScope<HttpRequestScope>(s => { ... });` 内で `s.resolve<RequestHandler>().method()` と呼びます。`mise run aot-di-scopes` で[同時に開いた2つの子](examples/di-scopes/main.nx)の共有・分離・解放後の振る舞いを確認できます。
- **DI の配置（既定）**: アプリ共有分は 1 個のアリーナに載せ、`App.run()` 後に解放します。子は境界を開くたびに別のアリーナを確保し、同期ブロック末尾でその子だけを解放します。`naxus graph <main.nx>` は親と子を分けて表示します。`compile --di-stack` はスタック候補の親だけをスタックに載せます。
- **`console.log(x, …)`** — TypeScript と同様の **組み込み**（`import` 不要）。引数は **1 個以上の `double`**。実体は [`runtime/naxus_rt.c`](runtime/naxus_rt.c)。**実行は `mise run aot`**（`lli` だけではランタイム未リンク）。
- **`Http.serve(port, this.<field>)`** — 組み込み入口。表層は [`stdlib/http/`](stdlib/http/) の型 + Controller（**`handle(req: HttpRequest)`** → **`HttpResponse`**、`contentType` 含む）；**`Http.parseQuery`** / 同期 **`Http.get`**。床は [`runtime/naxus_http.c`](runtime/naxus_http.c)。POST body の **`Json.decode<Struct>(req.body)`**（`List` / `Map` フィールド MVP 含む）。スモーク: **`mise run aot-http`**（[0014](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0014-http-request-response-handler.md) / [0017](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0017-http-route-decorators.md)）。
- **`Kv.set(k, v)` / `Kv.get(k)` / `Kv.del(k)`** — 組み込みのプロセス内 **string → string** KV（のち std `Map` へ移行予定）。`get` は無いキーで空文字。実体は [`runtime/naxus_kv.c`](runtime/naxus_kv.c) + `naxus_rt.c`。スモーク: **`mise run aot-kv`**（[`examples/kv/`](examples/kv/)）。
- **Postgres（DI）** — `Pg`（[`stdlib/db/pg`](stdlib/db/pg.nx)）+ 例の `PgAdapter`（lifecycle）；業務は `from` / `select` / `many` + [`@Transactional`](stdlib/db/transactional.nx)。import `stdlib/db/...`（[`examples/pg/`](examples/pg/)、[`examples/pg-http/`](examples/pg-http/)）。Postgres を **127.0.0.1:5432** で起動し **`mise run pg-init`** のあと **`mise run aot-pg`**（[`scripts/pg-init.sql`](scripts/pg-init.sql)）。[adr 0004](https://github.com/naxus-lang/naxus-docs/blob/main/adr/common/0004-io-stream-open-close.md) / [dbms 0002](https://github.com/naxus-lang/naxus-docs/blob/main/adr/dbms/0002-pg-request-transaction.md) / [dbms 0003](https://github.com/naxus-lang/naxus-docs/blob/main/adr/dbms/0003-schema-catalog-query-builder.md)
- **組み込み `Map`**（`import` 不要・**TypeScript の `Map` と同型の方針**）— `new Map<string, Point> { ("k", { x: 1.0, y: 2.0 }) }` など。メソッドは `setString` / `getString` / `setPoint` / `getPointInto`。床は [`runtime/naxus_map.c`](runtime/naxus_map.c)。スモーク: **`mise run aot-map`**（exit **225**）。設計は [adr 0012](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0012-std-map-ownership-and-struct-refs.md) / [0015](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0015-http-surface-map-builtin.md)。

**よく出るエラー（`!> …`）**

| メッセージの例 | 対処 |
|----------------|------|
| `コンストラクタの型 X がプログラムにありません` | 表示される `import { X } from './….nx';` をそのファイルに追加 |
| `import を解決できません` | 相対パス・`.nx` 拡張子・ファイルの有無を確認 |
| `import { Foo } は … と一致させてください` | kebab ファイル名に対応する PascalCase 名で import |
| `DI グラフに循環があります: A → B → A` | ctor 依存の輪をどこかで切る |
| `console.foo は未対応` | 組み込みは **`console.log(...)` のみ**（引数 1 個以上） |
| `path:行: …` | そのファイルの該当行の構文を修正 |

[`examples/main.nx`](examples/main.nx):

```ts
import { GreetingService } from './greeting-service.nx';

class App {
  constructor(private greeting: GreetingService) {}

  run() {
    return this.greeting.text();
  }
}
```

[`examples/greeting-service.nx`](examples/greeting-service.nx) に `class GreetingService`（`string` を返すメソッド）を定義。[`examples/sum-service.nx`](examples/sum-service.nx) は `double` + `console.log` の追加例。

## 言語（現状）

- `import { Name } from './file.nx';` / **`struct`**（データ専用・フィールドのみ）/ **`class`**（DI + メソッド）/ `constructor(private x: Type)` / `this.field.method()`
- **`console.log(expr, …);`** / **`Http.serve(port, this.field);`** / **`Kv.set` / `Kv.get` / `Kv.del`** / **`new Map<…> { … }`** — 組み込み（クラス用 `import` とは別）
- **所有権（MVP）** — 非コピー型ローカルの `return` でムーブ、ムーブ後参照・引数/`this.フィールド` 由来の非コピー `return` はコンパイルエラー（[adr 0013](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0013-ownership-static-check-mvp.md)）
- 文・式: `let` / `return` / `if` / C 風 `for`、`//` コメント
- 数値は **`double`**。リテラル **`"..."`** と **`string`** 戻り値・ローカル（MVP）あり。コンストラクタの型名は **クラス型のみ**（DI 用）。**`struct`** は **`new Point { … }`** / **`p.field`**（Map 値の省略形 `{ x: … }` のみ可）。**ジェネリック struct**（`struct Box<T> { … }`、`new Box<Point> { … }` → 単態化 `Box_Point`）は MVP。[`examples/generics/`](examples/generics/) と `mise run aot-generics`。メソッド仮引数は **`p: Point`**（参照渡し）または **`a`**（暗黙 `double`）。
- **`App.run()`** の戻りは `double` または `string`。`string` のとき AOT 実行は stdout に出力し **exit 0**。

## 便利なタスク

| タスク | 説明 |
|--------|------|
| `mise run doctor` | Rust / LLVM の確認 |
| `mise run build` | `cargo build` |
| `mise run nx` | `examples/main.nx` → `out/examples/main.ll`（コンパイラ直叩き） |
| `mise run graph` | DI グラフ・配置見積もり |
| `mise run aot` | `nx` + `clang` + `runtime/naxus_rt.c` → `out/examples/main`（既定例: stdout `naxus`、exit 0） |
| `mise run lli` | `llvm-as` + `lli`（console 未使用の IR 向け） |
| `mise run test-nx` | コンパイルのスモークテスト |
| `mise run aot-http` | [`examples/http/main.nx`](examples/http/main.nx) + curl（GET `/` → `hello`） |
| `mise run aot-bench` | [`examples/bench/main.nx`](examples/bench/main.nx) — 1..10000 の和 **50005000**（`$?` は **8**＝下位8ビット）＋ `time` |
| `mise run aot-kv` | [`examples/kv/main.nx`](examples/kv/main.nx) — DI + set/get/overwrite/del（stdout **`2`**、exit 0） |
| `mise run pg-init` | `users` テーブル + テスト行（`user=postgres` / `dbname=postgres`） |
| `mise run aot-pg` | [`examples/pg/main.nx`](examples/pg/main.nx) — `from(users).select([id,name]).many()`（`pg-init` 込み、成功時 exit **0**） |
| `mise run aot-struct` | [`examples/struct/main.nx`](examples/struct/main.nx) — `Point` を **`GeometryService.lengthSq(p: Point)`** に参照渡し（exit **25**） |
| `mise run aot-generics` | [`examples/generics/main.nx`](examples/generics/main.nx) — **`new Box<Point>`** 経由で `lengthSq`（exit **25**） |
| `mise run aot-tuple` | [`examples/tuple/main.nx`](examples/tuple/main.nx) — **`Tuple<double,double>`**（exit **25**） |
| `mise run aot-map` | [`examples/map/main.nx`](examples/map/main.nx) — 組み込み **`Map`** + Point/`lengthSq`（exit **225** = 200+25） |

計算ベンチは HTTP や `console.log` なしの **ループ・DI のみ**（[戦略メモ](https://github.com/naxus-lang/naxus-docs/blob/main/design/strategy-and-milestones-memo.md) の「ベンチ／計算ループ」）。[`examples/sum-service.nx`](examples/sum-service.nx) は同型の小さなデモ（N=3）。

## 関連リポジトリ

| リポジトリ | 役割 |
|-----------|------|
| [naxus-docs](https://github.com/naxus-lang/naxus-docs) | ADR、`design/`、エージェントスキル |
| naxus-lsp | （未作成）Language Server |

## 次のステップ

- 意味解析の拡張（エラー位置・型の段階的強化）— [`adr/compiler/0004`](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0004-semantics-in-naxus-syntax.md)
- **naxus-lsp**（診断 MVP）— [`adr/lsp/0001`](https://github.com/naxus-lang/naxus-docs/blob/main/adr/lsp/0001-diagnostics-from-naxus-syntax.md)
- ライブラリ manifest（`naxus.toml`）— 提案のみ [adr/compiler/0006](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0006-naxus-toml-proposed.md)

## `.gitignore`

[gitignore.io](https://www.toptal.com/developers/gitignore?templates=windows,macos,linux,visualstudiocode,rust) のテンプレートから生成しています。