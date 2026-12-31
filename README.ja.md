# Naxus Alpha

[English](README.md) · [ライセンス](LICENSE) · [第三者の依存](THIRD_PARTY.md)

Naxus は TypeScript に近い構文でネイティブアプリを開発する言語です。
[最初の例](compiler/examples/main.nx)では、コンパイラがコンストラクタの引数から
[GreetingService](compiler/examples/greeting-service.nx) を解決します。

## Naxus 製開発版のワークスペース

[メンバー一覧](naxus.workspace.toml) に従い、[cli](cli/src/main.nx)、[compiler](compiler/src/main.nx)、[pm](tools/pm/src/main.nx)、[開発サーバー](tools/dev/src/main.nx)、[デバッガー](tools/debug) を個別にビルドします。ツール間で共有する設定の読み取り、版の比較、固定版の検証は [tooling](tooling/src/main.nx) の公開 API から利用します。各ツールは `workspace:tooling` を通常依存として宣言します。LLVM の生成・リンクと JS の生成はコンパイラに残し、数値と文字列の整形だけを共有します。候補探索と書き込みは pm が担当します。Rust 版 [LSP と VS Code 拡張](tools/lsp) も同じリポジトリで管理します。

初回は macOS arm64 で履歴を含む checkout を用意し、[ローカル SDK の手順](#開発者向けのローカル-sdk-作成試験)で `mise run package-mise` を実行します。[起点の復元](compiler/scripts/bootstrap/seed.py)では公開版 alpha.2 の SHA-256 を検証してから、`81f9c7f` の一時コピーで tooling の import を相対指定に戻します。その出力で同じコミットの未変更ソースを再ビルドし、固定した IR の SHA-256 と両方のオブジェクト・実行ファイルの一致を確認します。その後、標準のファイル・ストリーム・プロセス API に対応した `64b4074` をビルドし、現行ソースをそのままコンパイルします。オフラインで再実行する場合は `NAXUS_ALPHA_ARCHIVE` に取得済みの同じアーカイブの絶対パスを指定できます。

`SEED="$(cat compiler/out/self-hosted/stages)/candidate"` で直近の配布候補を参照できます。検査の一時ディレクトリを削除した後は再作成してください。`check-architecture`、`check-parser-project`、`check-self-hosting`、`check-examples` はこの候補を使います。開発 SDK と比較する場合だけ `NAXUS_VERIFY_SDK` で明示します。`survey-compat` には同じビルドの世代別の記録も必要です。

既存の開発 SDK から繰り返しビルドする場合は、`@Module` の公開名と明示した入口からのワークスペース依存解決に対応する自己ビルド済みの開発版を `SEED`、新規出力先の絶対パスを `DEST` に指定します。ワークスペースに未対応の SDK から直接ビルドすることはできません。alpha.1 の Rust 製 CLI とは機能が異なります。

```sh
cargo build --locked --release --manifest-path tools/lsp/Cargo.toml
python3 -B compiler/scripts/bootstrap/build-workspace.py "$SEED" "$DEST"
"$DEST/bin/naxus" --dry --package ...compiler check
"$DEST/bin/naxus" check
"$DEST/bin/naxus" test --all --jobs 3
"$DEST/bin/naxus" --package cli build --release
"$DEST/bin/naxus" --package pm build --release
python3 -B compiler/scripts/bootstrap/test-workspace.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-public-modules.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-native-values.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-native-requirements.py "$DEST"
# macOS の @naxus/crypto には Homebrew の openssl@3 が必要です。--listen を付けるとループバック API も確認します。
bash compiler/scripts/bootstrap/test-auth-crypto.sh "$DEST"
python3 -B compiler/scripts/bootstrap/test-retired-requires-structure.py
PROBES="$(mktemp -d)/sdk"
python3 -B compiler/scripts/bootstrap/build-comparison.py "$DEST" "$PROBES"
python3 -B compiler/scripts/bootstrap/test-web-screens.py "$DEST" --comparison "$PROBES"
python3 -B compiler/scripts/bootstrap/test-retired-requires.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-standalone.py "$DEST"  # LLVM と QEMU があれば --qemu を追加
python3 -B compiler/scripts/bootstrap/test-resolved-dependencies.py "$PROBES"
python3 -B compiler/scripts/architecture/test-package-resolution.py
python3 -B compiler/scripts/bootstrap/test-registry.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-package-definitions.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-driver.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-analysis-structure.py
python3 -B compiler/scripts/bootstrap/test-analysis.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-generation.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-desktop-structure.py
python3 -B compiler/scripts/bootstrap/test-desktop-native.py "$DEST"  # macOS 開発 SDK
python3 -B compiler/scripts/bootstrap/test-private-libraries.py "$DEST"  # ローカル登録と移動先での起動
python3 -B compiler/scripts/bootstrap/test-tailwind.py "$DEST" --reject-only  # ダウンロードなし
# CSS 生成の試験には macOS arm64 用の Tailwind 公式 CLI v4.3.5 を指定します。
# python3 -B compiler/scripts/bootstrap/test-tailwind.py "$DEST" /path/to/tailwindcss-macos-arm64
python3 -B compiler/scripts/bootstrap/test-js.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-js-plan.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-templates.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-browser.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-static-web.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-public-get.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-routing.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-platform.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-hydration.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-site.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-hmr.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-dev.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-debug.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-component-debug.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-component-instances.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-state-debug.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-browser-debug.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-stages.py --seed-sdk "$SEED"
```

`test-public-get.py` は [Native の描画例](compiler/scripts/bootstrap/fixtures/public-get/) から、起動時に登録した公開パスを匿名で取得します。
通常の API 転送は `test-static-web.py` で別に検証します。両方とも接続先はループバックです。
公開 GET の HTTPS 試験には OpenSSL 3 が必要です。試験用の認証局と証明書を一時ディレクトリに作成し、試験プロセス内だけで信頼します。
配備先のサービスや認証情報は使いません。

[Web 画面の例](compiler/examples/web-screens/)で `naxus debug` を実行し、片方のカウンターを操作してから「About」に移動します。同じ経路表を使う二つの画面で、状態が独立していることを確認できます。固定文言を編集して保存すると表示が更新されます。

Native の入口で `@WebApplication({ root: Shell, routes: AppRoutes })` のように登録します。画面を登録すると、同じ `naxus build` で実行ファイルと `main.mjs` が生成されます。Debug では `main.mjs.map` も出力します。画面の経路情報は引数の有無にかかわらず `private route: ActivatedRoute` で受け取り、パス引数の型は登録したページの `params` から決まります。

通常の Web 配信で初期 HTML を生成するときは、公開ルートに `render: RenderMode.Server` を付け、Native のサービスから `import { ServerViews } from "@naxus/ssr/server-views";` を参照します。ビルド中に検査した同じ UI から `renderPageN(...)` と `localizedPageN(catalog, prefix, ...)` が解決されます。N は登録順の0始まりです。英訳などの辞書は `i18n/` の検証済み JSON を用い、テンプレートの固定ラベルを翻訳します。URL の接頭辞はルートリンクに使います。値、繰り返しのキー、版の照合には元の型付き引数を使います。

Web アプリケーションの入口は `return this.web.listen(8080, this.pages);` とします。コンストラクターに注入した pages の `render(path: string, query: string)` が要求ごとに `HttpResponse` を返します。引数はパス、先頭の `?` を除いたクエリです。サーバーは GET と HEAD を対象に、ルート表でクライアント配信から分けます。標準の `listen(8080)` は既存の配信を使います。

設定が必要なら第3引数に起動サービスを渡し、`resolve(fallback: int): int` で `WebDelivery.resolve(fallback)` を呼びます。配信物の照合後、待ち受け前に `WebDelivery.apiPort()` で公開 GET の宛先を設定します。`WebDelivery.pages("ja en", true)` は二文字の言語区間と、未登録の画面を描画サービスで処理する指定です。ポート0を返すと起動を中止します。同じ SDK の RealWorld の `tools/check_native_pages.py` で両構成の描画を確認できます。

アプリの `target`、`[web]`、手動マウント、`naxus dev` は受け付けません。旧設定を含む[計算の例](compiler/examples/js-calculation/)やブラウザ用の比較試験は、上で作成した[試験専用の SDK](compiler/scripts/bootstrap/build-comparison.py)（`PROBES`）を使います。

[SSR の試作](compiler/scripts/bootstrap/fixtures/hydration)は、上記の `test-hydration.py` がルーティング例の一時コピーで実行します。検査済みの外部 HTML から Native の描画用ソースを生成し、要求スコープと Chrome の初回操作・離脱を確認します。`python3 -B compiler/scripts/bootstrap/measure-hydration.py "$PROBES" /tmp/naxus-hydration.json` で比較用の生データを保存できます。いずれも Chrome が必要です。

[外部テンプレートの検索例](compiler/examples/templates/)では、`@Component` の `templateUrl` で HTML を指定します。`check` と `build` がテキスト・属性・プロパティ・イベントを検査し、HTML の行と列を報告します。埋め込みは使用できません。この例では型検査までを行います。

[親子コンポーネントの検索例](compiler/examples/components/)は、外部 HTML を使って同じ型の入力欄を二つ生成します。画面単位の DI、入力と通知、購読の解除を確認できます。

[状態管理の検索例](compiler/examples/store/)は画面単位の `Store<SearchState>` から検索語、都市の一覧と件数を導出します。App は親子コンポーネントの例と共通です。検索語と件数は画面に、変更された値と該当する都市はコンソールに表示します。

[フォームの例](compiler/examples/forms/)では、同じ `FormGroup<Profile>` と保存ハンドラーをローカルと Store 連携で使えます。外部 HTML の `[storeForm]` で Selector を指定し、同じ構造体を受け取る Action と接続します。

[静的 Web の例](compiler/examples/static-web/) はパッケージ直下の `public/` に置いた HTML と CSS を配信します。開発 SDK で例のディレクトリから `naxus build --release` を実行し、`./out/release/static-web --port 8081` で起動します。`http://127.0.0.1:8081/` を開き、Ctrl+C で停止できます。ファイルを変更したときは再ビルドしてください。実行時にソース一式、JS 実行環境、API、DB は不要です。

画面を登録した場合は `./out/release/.naxus-web/native --port 8081` で配信用の一式を起動します。`--api-port 19273` を追加すると `/api` とその下の要求を、別に起動したループバックの API へ送ります。[4 メンバーの例](https://github.com/naxus-lang/naxus-realworld-example-app/blob/main/README.md#web-と-api-の分離起動)で両方の起動方法を確認できます。

Web は既定で API からの外部転送を拒否します。認可開始用に Web プロセスで `NAXUS_WEB_AUTH_PATH=/api/login` と `NAXUS_WEB_AUTH_ENDPOINT=https://identity.example.invalid/authorize` を両方設定すると、指定パスへの GET で固定 HTTPS 宛先にクエリを付けた302応答を返せます。Web 自身は転送先に接続しません。

比較試験では、[ルーティングの例](compiler/examples/browser-routing/)で履歴移動と画面の再生成を、[統合例](compiler/examples/site/)で検索語や選択を維持したまま固定文言を更新する動作を確認します。[ブラウザの例](compiler/examples/browser/)を使う `test-browser.py`、`test-dev.py`、`test-debug.py` は Chrome または Chromium をヘッドレスで実行します。必要に応じて環境変数 `CHROME` に実行ファイルを指定してください。開発 SDK で登録した画面を実ブラウザで検証するには `python3 -B compiler/scripts/bootstrap/test-web-screens.py "$DEST" --chrome "$CHROME"` を使います。

`naxus debug` または `naxus debug --headless` で、[ブラウザ操作と通信](https://github.com/naxus-lang/naxus-docs/blob/main/tooling/cli.md#ブラウザ操作と通信)の確認、状態と描画の観測ができます。

`naxus debug --stdio --components` を使うと、[専用タブのコンポーネントの親子関係と生存期間](https://github.com/naxus-lang/naxus-docs/blob/main/tooling/cli.md#コンポーネントの親子関係と生存期間)を確認できます。`naxus debug --stdio --trace-state` では、[Action から DOM への書き込みまで](https://github.com/naxus-lang/naxus-docs/blob/main/tooling/cli.md#状態と描画)を追跡できます。

ルートでの `check`、`build`、`test` は対象のあるパッケージを依存順に実行します。`--package pm...` は pm と依存先、`--package ...compiler` は compiler と依存元を選びます。`--package` を繰り返すと選択結果をまとめます。コマンドの前に `--dry` を付けると実行順だけを表示します。

メンバーからは `--package` を省略できます。出力先はルートの `.naxus/out/<名前>/<プロファイル>/` です。依存解決はルートの `naxus.lock`、取得済みパッケージは `.naxus/packages/` を共有します。配布用の処理は [GitHub Actions](.github/actions/verify-sdk/action.yml) と [.github/scripts/release](.github/scripts/release) に集約しています。


以降の旧版のコマンド例で `target/`、`scripts/`、`examples/` を直接参照する場合は `compiler/` を作業ディレクトリにします。

## 公式パッケージ

SDK の `packages/@naxus/` に含まれる公式パッケージは、依存の宣言なしで利用できます。
名前を指定すると、対応するファイルとその依存先だけを読み込みます。

```nx
import { Controller, Get, HttpOptions } from '@naxus/http';
import { Scoped } from '@naxus/di';
```

ファイルを直接指定する `import { Get } from '@naxus/http/get';` も使えます。
旧形式の `stdlib/http/get` は `@naxus/http/get`、
`packages/naxus-http/http-options` は `@naxus/http/http-options`、
`packages/naxus-db-orm/schema` は `@naxus/orm/schema` に変更してください。
旧形式はエラーになります。相対パスの書き方は変わりません。

## mise で SDK を導入する

[公式サイトの導入手順](https://naxus-lang.org/ja/docs/start) に従い、mise で SDK を導入します。[GitHub Releases](https://github.com/naxus-lang/naxus/releases) にも、配布物の SHA-256 を掲載しています。
対象は macOS Apple Silicon です。[mise](https://mise.jdx.dev/) をシェルで有効化し、Xcode Command Line Tools を用意します。
SDK には CLI、言語サーバー、LLVM バックエンド、ランタイム、公式パッケージを同梱します。利用者による Rust、Cargo、Python、LLVM の個別導入は不要です。

```sh
mise use -g github:naxus-lang/naxus@0.1.0-alpha.2
naxus doctor
```

### 開発者向けのローカル SDK 作成・試験

言語サーバーと拡張機能は [tools/lsp](tools/lsp) に含まれます。
下記のソースビルド環境を用意し、Rust の権利表示がなければ
`rustup component add rust-docs --toolchain 1.88.0` を実行します。
`mise run package-mise` で配布物を作成できます。グローバル設定を変更せず試す場合は
`mise run check-m25` で一時環境へのインストールと実行を検証できます。
VSIX の作成には開発用の Node.js 24 を使用します。コンパイラのルートで
`npm --prefix tools/lsp/editors/vscode ci --ignore-scripts --no-audit --no-fund`
を実行してから `mise run check-release` を実行すると、配布物の作成に加えて下書き作成の模擬試験とリリースノートの確認ができます。
[タグ用ワークフロー](.github/workflows/release.yml) は下書きまでを作成します。
取得済みの履歴からコミットの作成者と確定者のメールアドレスを確認し、SDK・VSIX・リリースノートにホームパスや個人用メールが混入していないか検査します。macOS のバイナリはアドホック署名を検証します。Developer ID 署名・Apple の公証は行いません。

信頼できる配布物と SHA-256 ファイルのあるディレクトリ（ローカルビルドでは `compiler/out/dist`）で次を実行すると、
ユーザーの mise グローバル設定に追加されます。再インストール用に配布物と検証ファイルを保存してください。

```sh
version=0.1.0-alpha.2
archive="$PWD/naxus-$version-macos-arm64.tar.gz"
digest=$(cut -d' ' -f1 "$archive.sha256")
mise use -g "http:naxus[url=file:///${archive#/},bin_path=bin,checksum=sha256:$digest]@$version"
```

リポジトリの外に移動して次を実行します。`naxus run` と生成した実行ファイルの両方が `Hello, Naxus!` を出力します。

```sh
naxus --version
naxus doctor
naxus new hello
cd hello
naxus check
naxus test --all
naxus run
naxus build --release
./out/release/hello
```

### VS Code・Cursor で使う

1. プロジェクトで `mise which naxus-lsp` と `naxus-lsp --version` を実行します。言語サーバーの版は CLI と一致します。
2. 拡張機能の「VSIX からインストール…」で同じリリースの `naxus-0.1.0.vsix` を選択します。ローカルでは `mise run check-release` で `compiler/out/dist/` に生成されます。
3. 信頼できるプロジェクトをフォルダーで開き、`.nx` ファイルを開きます。補完、定義へ移動、ホバー、引数ヒントが使えます。開発版では同梱された Naxus 解析器が未保存の依存先も含めて診断します。

拡張は mise が選択した CLI の隣から言語サーバーを起動します。CLI が見つからない場合は PATH を検索します。`naxus.languageServerPath` に絶対パスを設定するとその指定を優先します。制限モードではサーバーは起動しません。詳細は [エディタの導入と検証](tools/lsp) を参照してください。

### naxus.toml

現在位置から親に向かって最も近い `naxus.toml` を使います。以前の `[project]` は削除し、`name` と `version` を先頭に置いてください。
`src/main.nx` と `main.nx` のどちらかを自動検出します。両方ある場合は最初のテーブルより前に `entry = "src/main.nx"` などと指定します。
`naxus check main.nx` と `naxus compile main.nx` は設定ファイルなしでも利用できます。

```toml
name = "hello"
version = "0.1.0"

[paths]
"@app" = "./src"

[build]
output = "out"

[build.debug]
optimization = 0

[build.release]
optimization = 2
```

- 必須なのは先頭の 2 行です。`[paths]` は設定ファイルからの相対ディレクトリです。例の `@app/order` は `src/order.nx` を指します。公式の `@naxus` は予約名です。
- `[dependencies]` と `[dev-dependencies]` は外部依存の名前とバージョン文字列を宣言します。外部取得とロックファイルは未対応で、import 時に診断します。開発用依存は通常コードから debug でも使用できません。
- ビルド設定は例が既定値です。各モードで指定したキーだけ共通設定を上書きし、`optimization` は 0〜3 を受け付けます。テストも debug と release を共用します。`[build.test]` はありません。
- `build` と `run` は SDK の LLVM 20.1.8 で差分 IR を検証・最適化し、arm64 オブジェクトを生成します。通常は `out/debug` に `-O0`（C は `-g` 付き）、
  `--release` は `out/release` に `-O2` で生成します。
- `run --release -- arg` は引数を渡し、実行したプログラムの終了コードを返します。
  `--link demo.c` は C ソース、オブジェクト、静的ライブラリを追加します。複数回指定できます。
- `naxus clean` は現在のプロジェクトの検証済み実行ファイルと現在の IR キャッシュを削除します。
  他のファイルは保持し、実行ファイルが手動で変更されていれば停止します。
- WebSocket では OpenSSL 3、PostgreSQL では libpq と `pg_config` を使用します。生成直後の例ではどちらも不要です。

## テスト基盤

`naxus new hello` で [単体テスト](compiler/rust-compiler/src/templates/greeting-service.test.nx) と [仕様テスト](compiler/rust-compiler/src/templates/greeting.spec.nx) が生成されます。
クラス名はファイル名に対応させます。例えば `order-service.test.nx` は `OrderServiceTest`、`order.spec.nx` は `OrderSpec` です。

| コマンド | 動作 |
|---|---|
| `naxus test` | `src/**/*.test.nx` の `@Test()` を実行します。 |
| `naxus spec` | `spec/**/*.spec.nx` の `@Spec()` ごとにアプリを起動します。 |
| `naxus test --all` | 単体テストの後に仕様テストを実行します。 |
| `naxus test --coverage` | 単体テストによる行・メソッド・文・分岐の網羅率と未実行行を標準エラーに表示します。 |
| `naxus test --list` | ケースを実行せずに列挙します。 |
| `naxus test --jobs 2 greeting` | ファイル名・メソッド名・説明などに greeting を含むケースを絞り込み、同じファイル内で最大 2 件を同時実行します。 |

- `--release`、`--list`、部分一致フィルター、`--json` または `--junit` を両コマンドで使えます。実行結果は標準出力、ビルド診断は標準エラーに出ます。失敗や対象なしは終了コード 1 です。
- `@naxus/test` から必要な名前を import します。引数なしのメソッドに `@Test("説明")` や `@Spec("説明")` を付けます。`async`、`@BeforeEach()`、`@AfterEach()`、`@Skip()`、`@Timeout(1000)` に対応します。既定の制限は単体 5 秒、仕様 30 秒で、アプリ起動時間を含みます。
- `Expect` は `equal`、`notEqual`、`isTrue`、`isFalse`、`isNull`、`isNotNull`、`greaterThan`、`lessThan` を提供します。テストでも通常のアクセス規則を適用します。

### カバレッジの読み方

`--all --coverage` でも、単体テストが実行したコードだけを集計します。`src` の未実行メソッドと `main.nx` を分母に含め、テスト、モックの代替実装、SDK は除きます。

| 列 | 集計方法 |
|---|---|
| Lines | その行から始まる実行文が 1 文でも実行された行の割合です。 |
| Funcs | 呼び出されたメソッドの割合です。 |
| Stmts | 実行された文の割合です（C0）。同じ行にある文も個別に数えます。 |
| Branches | if の真偽と match の各分岐のうち、実行された経路の割合です（C1 相当）。 |
| Uncovered Lines | どの文も実行されなかった行番号です。連続する行は `5-7` のようにまとめます。 |

例えば `if (id > 0) { return 1; } return 0;` を 1 行に書き、`id = 0` だけでテストすると、Lines は 100%、Stmts は 66.7%、Branches は 50% です。複合条件の各要素の真偽（C2）は計測しません。

`All files` は全件の合算から求めた割合、`Covered` は実行件数と対象件数です。対象がない列は `-` です。端末では 80% 以上を緑、50% 以上 80% 未満を黄、50% 未満を赤で表示します。出力をファイルにリダイレクトするか、`NO_COLOR=1` を設定すると色を付けません。

### DB を起動しない単体テスト

次の例では `UserRepository.find(id)` が `UserStore.find(id)` を呼ぶと仮定します。
テストケースごとに新しいプロセスと DI グラフを使います。

```typescript
import { Test, Mock, Expect } from '@naxus/test';
import { UserRepository } from '@app/user-repository';
import { UserStore } from '@app/user-store';

class UserRepositoryTest {
  constructor(private repo: UserRepository, @Mock() private store: UserStore) {}

  @Test("指定した ID で検索する")
  findUser() {
    Mock.when(this.store.find(1)).thenReturn(42);
    Expect.equal(this.repo.find(1), 42);
    Mock.verify(this.store.find(1)).times(1);
  }
}
```

`Mock.when` はケースまたは `@BeforeEach()` の直下で宣言し、コンパイル時にケースごとの規則に変換します。
引数はスカラーリテラルで一致判定します。`thenReturn` にはリテラルや構造体の値、`thenThrow` にはエラー値を指定します。
一致しない呼び出しは失敗します。SQL の解釈や PostgreSQL の起動は行いません。型引数を伴う DB 操作や同じ引数数のオーバーロードには、型が確定したメソッドを持つクラスを挟んでください。

### 外部仕様のテスト

spec はアプリの実装を直接 import せず、直列に実行します。CLI では `Expect` の引数に `TestApp.stdout()`（末尾の改行を除去）や `TestApp.exitCode()` を指定します。
HTTP ではアプリが待ち受けるポートを指定します。起動後にループバックのポート接続を確認し、ケース終了時にプロセスを停止します。GET を使う場合はシステムの libcurl をリンクします。

```typescript
import { Spec, Expect, TestApp, Server } from '@naxus/test';

@Server(19084)
class HealthSpec {
  @Spec("ヘルスチェック")
  health() {
    Expect.equal(TestApp.get("/api/health"), "ok");
    Expect.equal(TestApp.status(), 200);
  }
}
```

`TestApp.status()` は直前の GET のステータスです。アプリには `NAXUS_ENV=spec` を渡します。DB 接続先を自動で切り替える機能はありません。DB を使う場合は隔離したテスト用接続先とデータを用意してください。

## ソースからビルドする

Xcode Command Line Tools（未導入なら `xcode-select --install`）と
[Homebrew](https://brew.sh/) を用意し、`brew install mise python openssl@3 zstd` を実行します。
Rust 1.88.0 と LLVM 20.1.8 は mise が導入します。初回はネットワーク接続が必要です。
信頼を許可する前に [mise.toml](mise.toml) を確認してください。

```sh
git clone https://github.com/naxus-lang/naxus.git
cd naxus
mise trust
mise install
mise run doctor
mise run build
mise run aot
```

`naxus` と `aot exit code: 0` が表示されれば成功です。

### コンパイラの変更と検証

`mise run structure` で crate の依存と機能名を確認できます。`mise run structure -- async_flow` は解析と LLVM の両側の実装・試験・ADR に絞ります。`mise run structure -- --package naxus-syntax --json` はディレクトリ、単体テストファイル、Cargo 登録済みの仕様テストを返します。

`mise run structure -- numeric --package naxus-syntax --tests` は共有解析器の数値試験を役割付きで返します。実装だけなら `--implementation`、設計判断だけなら `--adr` を使います。[案内の書式](compiler/scripts/architecture/README.md)も参照してください。

引数の解釈は [CLI](compiler/rust-compiler/src/cli/commands)、コンパイル手順・キャッシュ・生成物の管理は [driver](compiler/rust-compiler/src/driver) にあります。
[共有解析器](compiler/rust-compiler/crates/naxus-syntax/README.md) が検査済みの入力を [LLVM バックエンド](compiler/rust-compiler/crates/naxus-codegen-llvm/src) に渡します。M32.2.3 の [LSP](tools/lsp) は自己ホスト SDK の Naxus 解析器を使用します。
Rust の外部仕様テストは各パッケージの `tests/**/*.spec.rs` を `Cargo.toml` に登録します。
[Naxus 製コンパイラ](compiler) の単体テストは `src/**/*.test.nx`、外部仕様テストは `spec/**/*.spec.nx` に置きます。

| 確認する内容 | コマンド |
|---|---|
| 現行コンパイラの単体・仕様、依存解決、配列・数値、確保失敗時の解放 | 自己ホスト SDK を用意し `mise run check-compiler-current` |
| 旧 Rust コンパイラの全パッケージ | `mise exec -- cargo test --manifest-path compiler/Cargo.toml --workspace --locked` |
| 両世代のサンプル | SDK 作成後に `mise run check-examples` |
| 依存方向、ビルド対象、テスト登録、案内のリンク、並列数とリンク対象の整合 | `mise run check-architecture` |
| 未完成の構文・深い式・循環依存・生成した入力の診断と IR | `mise run check-frontend` |
| LLVM 側の変更による増分キャッシュの失効 | `mise run check-build-id` |
| Naxus 製パーサーの Debug・Release テスト | `mise run check-parser-project` |
| 展開済み Alpha SDK との IR・診断・終了コードの比較 | `mise run compare-alpha -- /path/to/bin/naxus` |

`check-compiler-current` は直近の配布候補か `NAXUS_VERIFY_SDK` で指定した開発 SDK を使い、旧コンパイラを起動しません。依存解決、生成 IR、実行結果を旧版とも照合する場合は `mise run check-bootstrap` を使います。

[Developer Preview](.github/workflows/preview.yml) は、作業ブランチへの push でその先端を、プルリクエストで統合予定の内容を検査します。どちらも Linux でパッケージ解決とコンパイラの構造に関する軽量な回帰試験を行います。プレビューのリンク、依存一覧と `Cargo.lock` の一致、ソース内の機密情報も検査します。プレビューの検査はリポジトリのルートで `python3 -B compiler/scripts/check-preview.py` を実行して再現できます。プルリクエストを作る前に、変更箇所に応じた試験を手元でも実行します。

`main` への push による Developer Preview の自動実行は一時停止中です。手動実行では、macOS で [SDK 全体の検証](.github/actions/verify-sdk/action.yml)を行います。[回帰試験](.github/actions/verify-sdk/regression.py)のうち、構造検査と旧版パーサーの Release 試験はビルド中に開始します。停止中の `main` 用ジョブでは、第1世代、Release 第2世代の順にビルドします。その後に Release 第2世代を使った SDK 候補の組み立てと、世代間比較用の Rust 版・第1世代の結果収集を並行して進めます。JS の比較には組み立てた SDK を使います。

候補と検査用のファイルがそろい次第、macOS の5ジョブを開始します。各ジョブは同じ実行の成果物 ID とアーカイブの SHA-256 を展開前に確認します。コンパイラ担当の1台が、入力とビルド環境を照合し、Release 第3世代と Debug 第2・第3世代を生成します。両構成で第2・第3世代のバイト一致、同梱したコンパイラと Release 第3世代の一致を検証します。世代間比較では参照結果のハッシュ、入力とケース一覧を照合してから、両構成の第3世代と比較します。同じ担当が旧版パーサーの Debug 試験、`doctor` と `check`、隔離導入、配布の模擬検査とソースプレビューも実行します。残る4台は世代の一致検査や基本動作確認を待たずに、比較用 SDK・生成経路・ランタイム・Web の回帰試験を各3件ずつ、計最大12件並行して進めます。1群が失敗しても他群を中止せず、全体の合格には5群すべての成功が必要です。2つの成果物は1日保持します。手動実行とリリースは Mac 1台で同じ回帰試験を最大10件並行実行し、うち長いコンパイルは最大5件です。

パーサーは旧版と現行版を Debug と Release に分け、現行版の Release は単体・コンパイラ仕様・プロジェクト仕様に分割します。生成経路の検査では、コンパイラ・エディタ・デーモンを並行して構築してから実行記録を照合します。世代間比較は1ケース内の照合順を保ったまま2件ずつ進めます。比較用 SDK が必要な試験だけがその生成を待ちます。試験ごとに一時ディレクトリとログを分け、失敗や前提不足による未実行があれば全体を失敗とします。

Rust 製のツールと自己ホスト版を並行してビルドします。手動実行とリリースでは両構成で世代の一致を確認してから、Release 第3世代で配布候補を組み立てます。

停止中の `main` 用ジョブでは、ビルド環境と入力が一致し、ファイルのハッシュを照合できたときに LLVM バックエンドと固定版の Naxus 製コンパイラを再利用します。旧 Rust 版のビルド、両世代の比較、SDK と LSP の検証は維持します。手動実行とリリース時はキャッシュを使わずに構築し、[旧 Rust 版の単独試験](.github/actions/verify-sdk/standalone-rust.sh) も実行します。

`compile --emit-units` の出力先は入力ごとに分けます。分割数を減らすと、前回の `.naxus-units` の記録と内容が一致する余分な IR だけが削除されます。変更済みのファイルや、記録のない旧版の IR がある場合は、空の出力先を指定してください。

## SDK から HTTP API を作成する

```sh
naxus new my-api --template http
cd my-api
naxus test --all
naxus run
```

単体テストと HTTP 仕様テストを同梱します。待ち受けはループバックに限定しています。M32.1.2 の開発 SDK は [API アプリの入口](compiler/templates/http/main.nx) に `@naxus/app` の `ApiApplication` を使います。`naxus spec` で `/api/health` の応答を確認できます。
別のターミナルで `curl -fsS http://127.0.0.1:8080/api/health` を実行し、HTTP 200 と本文 `ok` を確認します。Ctrl+C で終了します。

## ソースから HTTP API を実行する

[Web の例](compiler/examples/web/main.nx)は WebSocket も含むため libcrypto が必要です。
どちらの例も DB や他の Naxus リポジトリを使いません。

```sh
python3 -B scripts/build-web.py examples/web/main.nx -o out/web/app
out/web/app
```

別のターミナルで `curl -fsS http://127.0.0.1:19084/api/health` を実行すると
`ok` が返ります。最初のターミナルで Ctrl+C を押すと停止します。

## 制限と報告先

仕様と API は変更される可能性があります。本番運用や他の OS での導入は未検証です。
nullable 変数の再代入には未対応です。macOS で256接続を一斉に開くと接続がリセットされる場合があります。
外部パッケージの自動取得とエディタからのテスト実行は未対応です。
[Issues](https://github.com/naxus-lang/naxus-docs/issues) に、秘密情報を除いた最小の再現例、版、環境、期待値、実際の出力をお寄せください。

Naxus は AI を活用して開発しています。言語設計、アーキテクチャ、開発方針は開発者自身が決定しています。

## 開発リファレンス

[Rust 製コンパイラと SDK](compiler/rust-compiler/README.md) ・ [Naxus 製コンパイラ](compiler/README.md) ・ [共通 LLVM バックエンド](compiler/backend/llvm/README.md)

Apple Silicon では `mise run build` が固定版 LLVM から共有ライブラリを作成します。初回のリンクには時間がかかります。
`naxus doctor` は実際に読み込んだ LLVM の版を確認します。欠落や不一致の場合は SDK を再導入するか、ソース環境で `mise run build` を実行してください。
Apple clang は C・アセンブリのコンパイルと最終リンクを担当し、`CC` で変更できます。生成したアプリに LLVM の導入は不要です。
`naxus compile` は従来どおりテキスト IR を出力します。開発用の個別ベンチマークには外部 clang を使うものがあります。

## M21.7〜M22 の分割代入・関数型・非同期処理

[動作例](compiler/examples/async/main.nx) では、型エイリアス、外側の値を読むアロー関数、複数の非同期結果を組み合わせています。

```nx
async load(id: int): Future<int> {
  await Task.yield();
  return id * 10;
}

async run() {
  let [a, b] = await Task.all([this.load(1), this.load(2)]);
  let { left, right } = await Task.all({ left: this.load(3), right: this.load(4) });
  console.log(a + b + left + right);
  return 0.0;
}
```

- 組み込み Tuple とタプル式を廃止しました。[分割代入](compiler/examples/destructure/main.nx)と名前付きのフィールドを使用してください。
- ファイル先頭の `type Op = (n: int) => int;` とローカルの `let f: Op = n => n + offset;` を使用できます。関数の実体は呼び出し時に静的に展開します。末尾で関数を返すファクトリにも対応します。スカラーを返す同期関数は `let op: Op = flag ? add : sub;` のように実行時に選択できます。コレクションへの格納には未対応です。
- Future は最初の駆動まで本体を実行しません。同期入口からは `Task.run(this.load(1))`、async 内では `await this.load(1)` を使います。Future の未消費と二重取得を診断します。
- `Task.spawn` は同じブロックの子を登録します。指定した子の完了を待ち、残る子はブロックを抜ける前に回収します。件数が実行時に決まる場合は `let results = await Task.all(xs.map(x => this.work(x)));` で結果を List として取得できます。引数は 1 個で、戻り値の型を明示します。分岐やループ内で子ごとに異なる回数だけ中断できます。この経路の引数・結果・ローカルには int、double、boolean が使えます。[例](compiler/examples/async-state/main.nx) を参照してください。固定個数の Task.all と Task.spawn は入れ子にも対応します。固定個数のグループは単一スレッドの FIFO と親のスタックを使用します。子の明示的な `await Task.yield()` で順番を譲ります。処理を切り替えられる範囲や制約は ADR 0073 を参照してください。
- `mise run check-m22` は LLVM、ASan・UBSan、確保失敗、直接分割、ThinLTO、AArch64 QEMU を検証します。非同期の[性能測定](#性能測定)は別リポジトリで実行します。

## M24 の HTTP サーバー

M32.1.2 以降の開発 SDK では `naxus new my-api --template http` で API アプリを作成できます。[web](compiler/examples/web/main.nx) は Controller を直接 import し、注入した [HttpConfig](compiler/examples/web/http-config.nx) で待受前に設定します。

```ts
import { ApiApplication } from '@naxus/app';
import { HttpServer } from '@naxus/http';
import { HttpConfig } from './http-config.nx';
import { ApiController } from './api-controller.nx';
import { FeedController } from './feed-controller.nx';

@ApiApplication()
class App {
  constructor(private server: HttpServer, private config: HttpConfig) {}

  run() {
    this.config.configure();
    return this.server.listen(19084);
  }
}
```

[ApiController](compiler/examples/web/api-controller.nx) の `@Scoped(HttpRequestScope)` は Keep-Alive でも毎回新しい状態を作ります。指定がない場合は共有です。共有する class に可変フィールドを置くと診断します。[FeedController](compiler/examples/web/feed-controller.nx) に SSE のイベント ID と再接続、容量付きの Observable からの取り出し、WebSocket の受信と返信があります。

```ts
@WebSocket("/echo")
async echo(socket: WebSocketConnection) {
  for await (let message of socket.messages()) {
    await socket.send(message);
  }
}
```

[web-pg](compiler/examples/web-pg/main.nx) は [HttpConfig](compiler/examples/web-pg/http-config.nx) で注入された `PgPoolSettings` に接続情報、接続上限、待ち件数、タイムアウト（ミリ秒）を設定してから HTTP の制限を指定します。短い SQL の比較用にワーカー1本と接続2本を使用します。単発の SQL は完了時に返却し、`@Transactional()` はハンドラーの終了まで接続を固定します。[DbController](compiler/examples/web-pg/db-controller.nx) の `await this.pg.queryBound<ProbeRow>(sql, value)` は型付きの行を返します。SQL の値にはバインド引数を使用します。

自己ホスト SDK の絶対パスを `sdk` に設定し、リポジトリのルートで実行します。これらの例は M32 の API 宣言を使用します。旧 Rust シードの `check-m24` はこの宣言に対応していません。

```sh
python3 -B compiler/scripts/bootstrap/test-web-sdk.py "$sdk"
python3 -B compiler/scripts/bootstrap/test-applications.py "$sdk/bin/naxus-compiler" --installed --release
python3 -B compiler/scripts/bootstrap/test-http-responses.py "$sdk"
python3 -B compiler/scripts/bootstrap/test-outbound.py "$sdk"
```

最初の 2 つの試験は一時 PostgreSQL クラスターを作成します。WebSocket には OpenSSL の libcrypto、DB には pg_config と libpq が必要です。DB サーバー側での実行中断には libpq 17 以上を使用します。

`test-outbound.py` は OpenSSL の `libssl`、`libcrypto` と証明書生成用の `openssl` コマンドを使用します。一時的な認証局を信頼する設定は試験用の子プロセスだけに適用します。`@naxus/http-client` のフォーム POST と JSON GET はローカルの対向先で検証し、外部サービスや実際の認証情報は使いません。

バイナリ専用の WebSocket では、受信した WebSocketBinary の bytes を List<int> として読み書きできます。各要素は 0〜255、1メッセージは最大 1 MiB です。

```ts
@WebSocket("/binary")
async binary(socket: WebSocketConnection) {
  for await (let message of socket.binaryMessages()) {
    await socket.sendBytes(message.bytes);
  }
}
```

待ち受けの既定値は 127.0.0.1 です。IPv4 または IPv6 を指定できます。次の旧 SDK 用の設定は `provideHttp(HttpConfig)` を使い、IPv6 ループバックで HTTPS、WSS、SSE を提供します。証明書チェーンと秘密鍵は実行環境で用意します。平文 HTTP の例は [HttpConfig](compiler/examples/web/http-config.nx) にあります。

```ts
import { HttpOptions } from '@naxus/http/http-options';
import { HttpsOptions } from '@naxus/http/https-options';

class HttpConfig {
  constructor(private http: HttpOptions, private https: HttpsOptions) {}

  configure(): void {
    this.http.bind("::1");
    this.http.limits(4, 4096, 512, 30000);
    this.https.tls("cert-chain.pem", "private-key.pem");
  }
}
```

HTTP/1.1 の本文は Content-Length または chunked で受け付け、復号後の上限は 1 MiB です。両方を指定した要求は拒否します。WebSocket 拡張と SSE の履歴保存は含みません。ADR 0076 に所有権、停止順序、使用上の制約を記載しています。

## M23・M23.5 のイベント配信

```ts
let updates = new Subject<int>();
let values: Observable<int> = updates;
let first = values.subscribe(x => console.log(x));
values.map(x => x * 10).take(2).subscribe(x => console.log(x));
updates.next(1);
first.unsubscribe();
updates.next(2);
updates.complete();
```

[同期配信](compiler/examples/reactive/main.nx)の出力は 1、10、20 です。戻り値を保持しない購読もブロックの終了まで有効です。[非同期の例](compiler/examples/reactive-async/main.nx)は for await と concatMap、[DI の例](compiler/examples/reactive-di/main.nx)はアプリと子スコープでの自動解除を示します。[並行実行の例](compiler/examples/reactive-window/main.nx)は mergeMap と switchMap を使います。

- `mergeMap(x => this.load(x), 2)` は最大 2 件を同時に進め、空いた枠から次を開始します。`switchMap` は直前の未完了処理を取り消します。完了を待つには `await sub.join()` または `s.complete()` を使います。
- `debounce(ms)` は末尾、`throttle(ms)` は先頭を選びます。時間判定は発行・join・完了時に行います。
- `let xs = s.toAsyncStream({capacity: 8, overflow: Overflow.DropOldest})` は for await で現在の待ち行列を読み出します。別スレッドからは Channel に送り、所有スレッドで `s.nextFrom(channel)` を呼びます。
- 共有 Provider は int、double、boolean、string に対応します。`private s = new Subject<string>({arena: 32});` と書くと 32 件分をアリーナに確保します。`subscribeAsync(this, x => this.save(x))` の保存先は所有者の async メソッドで、発行はハンドラーの終了まで待ちます。
- 整数を累積する場合は `private total: int;` が使えます。初期値は 0 です。

`mise run check-m23` で診断、配信順、解除、失敗時の解放、分割ビルドと QEMU を確認します。[測定手順](https://github.com/naxus-lang/naxus-benchmarks#m23-のイベント配信)と ADR 0075 に制約を記載しています。

## M22.5 の待機とキャンセル

[動作例](compiler/examples/async-events/main.nx) と [時計の差し替え](compiler/examples/async-clock/main.nx) を用意しています。

```nx
let controller = new AbortController();
let task = Task.spawn(Task.sleep(1000, controller.signal));
await Task.yield();
controller.abort();
await task;
```

最後の await は AbortError になります。個別の処理には `task.cancel()`、期限には `await this.load(id).timeout(3000)` を使います。時間の単位はミリ秒です。要求後も、実行中のファイル操作がバッファの使用を終えるまで回収を待ちます。

- `Task.readTextAsync(path)`、`Task.writeTextAsync(path, text)`、`Task.readLinesAsync(path)` は UTF-8 を扱います。書き込みは上書きです。DI では `import { AsyncFiles } from '@naxus/io/async-files';` を使います。
- `for await (let line of lines)` は 1 行ごとに処理し、break と return で終了できます。自作の列には `async *numbers(): AsyncStream<int>` と `yield` を使います。
- `Task.readSocketAsync(fd)` は接続済みの POSIX ソケットから最大 4,096 バイトを UTF-8 文字列として読み、EOF で空文字を返します。受信単位が不正な UTF-8 の場合は失敗します。`Task.writeSocketAsync(fd, text)` は部分送信を処理します。元の記述子は呼び出し側が管理します。
- TCP は `await Task.listenAsync("127.0.0.1", 0)` で待ち受け、`Task.socketPort(listener)` でポート番号を取得できます。`await Task.connectAsync(host, port)` と `await Task.acceptAsync(listener)` が返す int は実行スレッド内の管理番号です。作成元の呼び出しが終了するまでに使い、`Task.closeSocket(socket)` で閉じます。閉じ忘れた場合は呼び出し終了時に回収します。
- `await Task.writeBytesAsync(socket, bytes)` は List<int> の各値を 0〜255 に限定します。`await Task.readBytesAsync(socket)` は最大 4,096 バイトの List<int> を返し、EOF は空リストです。テキストとバイナリの読み書きは管理番号と接続済みの POSIX 記述子の両方を受け付けます。
- TLS は `connectTlsAsync(host, port)` と `acceptTlsAsync(listener, certPath, keyPath)` を await します。クライアントは信頼チェーンとホスト名または IP アドレスを検証します。サーバーは PEM 形式の証明書チェーンと秘密鍵を読みます。TLS の同一接続では読み書きを一つずつ await してください。
- `Task.race([this.a(), this.b()])` は同じ結果型の最初の完了を採用します。`let {a, b} = await Task.allSettled({a: this.a(), b: this.b()});` では `if (a.ok)` の内側で a.value、else 内で a.error を取得できます。スカラーのほか、所有する文字列、List、Map、構造体も扱えます。
- クロージャは配列リテラルまたは `new List<(x: int) => int>{}` に登録して `for (let handler of handlers)` で列挙できます。型付き List では分岐やループ内の add、同じクラスのメソッドへの引数・戻り値に対応します。登録時の int、double、boolean、string の値をコピーします。捕捉値の変更、this、借用の保持はできません。

ファイル操作と名前解決では、最初の依頼で実行スレッドごとにワーカーを 1 本起動し、同時に処理する依頼が増えた場合だけ最大 4 本まで増やします。メソッドをまたいで再利用し、通常は `main` または `naxus_run` の終了時に回収します。同期処理やタイマーだけのときは起動しません。

C ホストが複数の `naxus_run` で再利用する場合は、[runtime/naxus_async.h](compiler/runtime/naxus_async.h) の `nx_async_runtime_enter()` を最初の呼び出し前に、`nx_async_runtime_leave()` を最後の呼び出し後に実行します。同じスレッドで対にし、エラー時にも必ず終了してください。対象はファイル操作または名前解決用のワーカーを含むビルドです。ホスト入口の並行呼び出しの安全性は保証しません。

通常は `scripts/split_build.py` の runtime_links が必要なランタイムを選びます。生成 IR に含まれる操作に応じてファイル、行の列挙、ソケットの未使用経路を除外します。手動リンクではイベントを使う場合に runtime/naxus_async.c、core、console、-pthread と -DNX_ASYNC_EVENTS を追加してください。TCP、バイナリ操作には追加で list と -DNX_ASYNC_NET、TLS には -DNX_ASYNC_TLS と OpenSSL 3 の -lssl -lcrypto が必要です。独自のインストール先は OPENSSL_DIR で指定できます。組み込みでは `--entry baremetal --async-driver clock` と [時計用ヘッダ](compiler/runtime/naxus_clock.h) を使用できます。外部依存を一切許可しない --no-extern とは併用できません。

`mise run check-m225` で LLVM 検証、ASan・UBSan、失敗時の解放、タイマーの分布、ソケットの部分転送、ループバック TCP と TLS、ファイル、DI、QEMU（仮想時計と AArch64 カウンタ） を確認します。詳細は ADR 0074 に記載しています。

## M21 の並列処理

```nx
let values = [1, 2, 3, 4];
let sum = values.parallelSum(x => x * x);
console.log(sum);
```

- [並列操作](compiler/examples/parallel/main.nx)の標準プールはメソッド内で再利用します。ワーカー数を決める場合は `new ThreadPool(4)` と `pool.sum(values, x => x)` を使います。64 要素未満は逐次実行します。
- [Thread.scope](compiler/examples/threads/main.nx) の子は明示的な join またはスコープ終了までに完了します。[排他借用と移動](compiler/examples/thread-ownership/main.nx)には spawnMut と spawnOwned を使います。Channel は正の容量を持つ int の FIFO です。
- [Atomic](compiler/examples/atomic/main.nx) は単独で使えます。既定は SeqCst です。compareExchange は比較時の値を返します。対象は int、i32、u32、i64、u64、boolean です。
- M21 のワーカー内には従来の制限があります。子に this、DI、外部関数、領域の参照を共有できません。対応型と制約を参照してください。

```sh
mise run build
mise exec -- python3 -B scripts/split_build.py examples/threads/main.nx --compiler target/debug/naxus --units 1 -O2 -o out/threads
./out/threads
mise run check-m21
mise exec -- python3 -B scripts/check-m21.py --tsan
(cd ../naxus-benchmarks && mise run perf-threads)
```

ホスト側は POSIX threads を使用します。split_build.py が必要な C ファイルとリンクオプションを判定します。check-m21 には AArch64 QEMU と ASan・UBSan が必要です。TSan は別ビルドです。

## M20 の出力と依存制約

通常の入口は main、DI は Arena です。未使用のメソッドも型検査し、入口から参照されるメソッド・コールバック・解放処理だけを出力します。次の例はリポジトリ直下で実行します。

```sh
mise run build
python3 -B scripts/split_build.py examples/decimal/main.nx --compiler target/debug/naxus --units 1 -O2 -o out/decimal
python3 -B scripts/standalone.py examples/bench/main.nx --entry host --no-extern -o out/bench.o
python3 -B scripts/standalone.py scripts/m20/virt/main.nx --entry baremetal -o out/virt.elf
qemu-system-aarch64 -M virt -cpu cortex-a53 -nographic -monitor none -kernel out/virt.elf
```

- `--entry host` は `int32_t naxus_run(double *out)` を公開します。正常時は 0 を返し、書き込み可能な out に結果を格納します。NULL は -1、その他の失敗は非ゼロです。呼び出しごとに DI を初期化・解放します。ホストが提供する外部関数の動作はホストの責任です。
- `--entry baremetal` は QEMU virt の AArch64 ELF 用です。DI は Stack です。サンプルは UART に Hello Naxus を出力し、42 が返れば ! を加えて待機します。手動起動時は別の端末からプロセスを終了してください。`mise run check-m20` は QEMU を自動終了します。
- `compile` は IR まで生成します。`--runtime none` は Naxus ランタイムへの呼び出しを拒否します。`--no-extern` は Stack DI を選び、外部参照を拒否します。機械語の検査には standalone.py または split_build.py を使います。システムの通常起動処理は別です。
- 開発版ではクラスとメソッドの `@Requires(...)` を廃止しました。`NX2620` が示す位置から指定を削除してください。呼び出す実装と実行先から必要な機能を判定します。個々のメソッドで OS・ヒープ・ランタイムへの依存を禁止する保証はありません。
- ADR 0069 に対象範囲と制限をまとめています。

## 確保先を選択する

通常の `new` は既定のまま使えます。容量の見当が付く場合は `rows.reserve(1000);` で合計 1,000 件以上の格納領域を予約できます。[実行例](compiler/examples/allocators/main.nx) では外側の List に独立した値を取り出します。

```nx
let result = new List<Row> {};
Arena.with(a => {
  let rows = a.list<Row>(128);
  this.fill(rows);
  result.add(rows.pop());
});
```

- `a.list<T>()`、`a.map<string, T>()`、`a.object<Counter>({ count: 1.0, label: "old" })` はコールバック内の let 初期化で使えます。領域を選択した値は所有者を移動できません。通常の List 引数として渡せます。領域を閉じる前に所有フィールドを破棄します。
- `Arena.with(4096, a => { ... });` は領域内の容量をバイト単位で制限します。Map のキー、所有資源付きの行、object の個々の所有フィールドなど、別に確保する値は上限に含みません。
- 拡張可能な標準 Arena 内で `a.withFrame(f => { ... });` を繰り返すと、前回終了時に返した領域を再利用できます。手動 reset とコールバックからの return はできません。
- `Pool.with<Row>(128, p => { ... });` では所有資源のない struct を `let id = p.insert(row);` で登録します。`p.get(id)` はコピー、`p.has(id)` と `p.remove(id)` は boolean を返します。削除前の ID は再利用後に無効です。
- `Arena.with<Buffer>(a => { ... });` は C の `naxus_region_open_Buffer` をリンクします。[実装例](compiler/scripts/allocator-provider.c) と [確保契約](compiler/runtime/naxus_memory.h) を参照してください。

```sh
mise run build
target/debug/naxus compile examples/allocators/main.nx -o out/allocators.ll
xcrun clang -O2 out/allocators.ll runtime/naxus_{memory,list,map,rt}.c -o out/allocators
out/allocators
mise run aot-allocators
(cd ../naxus-benchmarks && mise run bench-allocators)
```

macOS の出力は順に 199、Naxus、199、199、42 です。領域と Pool を使うプログラムでは `runtime/naxus_memory.c` を追加でリンクします。List の内部呼び出し規約を変更したため、旧 IR や古い C オブジェクトとの混在は避けてください。ADR 0066 に制約とエラー処理をまとめています。

## 明示的な参照とポインタ

[実行例](compiler/examples/references/main.nx) では参照を使って struct、List の行、配列の要素を更新します。従来の引数渡しと添字の値コピーは維持しています。

```nx
move(p: MutRef<Position>): void { p.x = p.x + 1; }
read(p: Ref<Position>): int { return p.x; }
```

`this.move(&mut position)` で直接更新し、`this.read(&position)` で共有して読み取ります。`let row = &items[i];` で struct の行を借りると、最後に row を使う文まで List の変更や移動はできません。最後の使用後は同じブロック内で更新できます。

```nx
x(p: MutRef<Position>): MutRef<int> { return &mut p.x; }
```

```nx
let n = this.x(&mut p);
*n = 7;
console.log(p.x);
```

明示的な参照引数に由来する参照を返せます。候補が複数あればすべて保護します。[view の実行例](compiler/examples/views/main.nx) では `Ref<Position>`、`Ref<string>`、`Slice<int>`、数値をまとめて同期メソッドに渡します。view 自体の返却や所有フィールドへの保存はできません。ADR 0065 を参照してください。

生ポインタは `unsafe { let p = addressOf(&mut values); let q = ptrAdd(p, 1); *q = 30; }` のように扱います。この例では初期化済みの int 配列に 2 要素以上必要です。範囲、寿命、整列、アクセス権は実装者が保証します。ADR 0064 に制約をまとめています。

- `mise run aot-references` は通常の実行・範囲外の例外・生ポインタ・解放と診断を確認します。
- `mise run check-borrows-generated` は危険なコードの拒否を check と compile で照合します。
- [性能測定](#性能測定)の `bench-references` は ECS 更新、大きな行、文字列付きの行を比較します。[`bench-self-hosting`](#性能測定) の reference は expect 内でトークンを借ります。

## メモリレイアウト

[examples/layout](compiler/examples/layout/main.nx) の `Row` には 16 バイト境界の `Vector` を埋め込んでいます。フィールドを宣言順に置き、子の末尾の余白を含めて確保します。

```nx
console.log(sizeOf<Row>());                // 48
console.log(alignOf<Row>());               // 16
console.log(offsetOf<Row>("position"));    // 16
console.log(offsetOf<Row>("active"));      // 32
```

値はコンパイル時に `int` に確定します。フィールド名には直接の文字列リテラルを使います。文字列や List の参照先はサイズに含めません。`@naxus/memory/repr` の `@Repr("C")` は数値、数値の固定長配列、C 互換 struct のメモリ配置に対応します。関数の値渡しには以下の `extern "C"` を使います。`@naxus/memory/align` の `@Align(16)` で整列を指定できます。指定値は自然な境界以上、64 以下の 2 のべき乗です。

```sh
mise run build
target/debug/naxus layout examples/layout/main.nx
mise run check-layout
mise run check-layout-generated
(cd ../naxus-benchmarks && mise run bench-layout)
```

ADR 0063 に配置規則と対応範囲をまとめています。変更前の IR とオブジェクトは再生成し、同じ版の C ランタイムをリンクしてください。

## C ライブラリを直接呼ぶ

[実行例](compiler/examples/ffi/main.nx)と[宣言](compiler/examples/ffi/demo-ffi.nx)を参照してください。引数と戻り型を明示します。

```nx
extern "C" function demo_add(p: Pair): Pair;
extern "C" function demo_move(p: MutRef<Pair>): void;
extern "C" function demo_sum(p: Ref<Pair>): CInt;
```

`@Repr("C")` の struct は値、`&p` は読み取り、`&mut p` は更新用です。値渡しは macOS arm64 で実行検証済みです。Linux x86_64 System V は分類テストまでです。通常の `extern function` は従来のランタイム用で、暗黙の struct 引数・返却は拒否します。Naxus の `int` は `i32` と同じ符号付き 32 ビットです。符号付き 64 ビットの引数と戻り値には `i64` を使います。CInt・CUInt・CSize への変換は範囲を検査します。

```nx
let h = demo_new("hello");
if (h == null) { return "failed"; }
let s = demo_text(h);
return cCopy(s);
```

`demo_new` が返す NativeHandle はスコープ終了時に自動解放されます。@BorrowedFrom で指定した所有者から借りた CStr は、最後の使用まで所有者を保護します。文字列を残すときに cCopy で複製します。CBytes は長さを伴わないポインタです。unsafe 内の cByteAt、cCopyBytes、cCopyOwned は領域の有効性を呼び出し側が保証します。C 側で入力を保持する API は同期借用の対象外です。

`mise run aot-ffi` で ASan・UBSan と解放検査を実行します。`mise run aot-ffi-libpq` は pg_config と libpq を使用し、DB に接続せず [PGresult の列](compiler/scripts/ffi/main.nx)を読みます。通常のアプリには libpq は不要です。リンクには生成した LLVM IR、使用する C ライブラリ、対応するランタイムを渡してください。

メソッドの `NativeHandle<T>` 引数は呼び出し中だけ排他的に借用します。非 NULL と確認したローカル変数を渡してください。借用中の列がある場合や、同じハンドルを二重に渡す場合はコンパイルエラーになります。

構造体のコンパイル時展開には `Fields.count<T>()`、`Fields.name<T>(i)`、`Fields.kind<T>(i)`、`Fields.map<T>(式)` を使います。展開式では Field.index、name、kind、nullable を参照でき、Field.value は NULL 判定、string、int、double、decimal、boolean の順の引数から対象の式を選びます。[変換例](compiler/packages/@naxus/orm/pg-rows.nx)を参照してください。

## ファイル I/O と NativeHandle

`import { Files } from '@naxus/io/files';` で `Files` をコンストラクタに注入できます。`this.files.readText("input.nx")` は UTF-8 を検査し、失敗時に `IoError` を送出します。`writeText` は新規作成、`replaceText` は一時ファイルを使った置き換えです。

[ファイル入力版の字句・構文解析器](compiler/examples/compiler-mini/file/main.nx)、[バイナリコピー](compiler/examples/io/main.nx)、[記事の JSON Lines 出力](compiler/examples/cqrs-strict/export/main.nx) で使い方を確認できます。[packages/@naxus/io](compiler/packages/@naxus/io/README.md) にリンク方法と `NativeHandle<T>` の取得・借用・解放規約をまとめています。

## 任意精度の十進数

金額や料率は `0.1m` のように書きます。`decimal(3)` は整数、`decimal("19.95")` は十進文字列からの変換です。`double` と `f32` からの変換はできません。

```nx
let total = (19.95m * decimal(3) * (1m + 0.10m)).round(2, RoundingMode.HalfUp);
console.log(total); // 65.84
console.log(1m / 8m); // 0.125
console.log(1m.divide(3m, 2, RoundingMode.HalfEven)); // 0.33
```

`1m / 3m` など商が有限小数にならない場合とゼロ除算では [DecimalError](compiler/packages/@naxus/math/decimal-error.nx) を送出します。[計算例](compiler/examples/decimal/main.nx) と [Interceptor](compiler/examples/decimal/errors.nx) は `mise run aot-decimal` で検証できます。

`Json.encode` は decimal フィールドを十進文字列で出力します。`Json.decode` は指数を使わない十進文字列と JSON 数値を受け付けます。小数部の末尾のゼロは保持しません。PostgreSQL の連携例は [@naxus/orm](compiler/packages/@naxus/orm/README.md) にあります。

## CQRS と DI の制約

[使い方とサンプル](compiler/packages/@naxus/cqrs/README.md) では、通常の DI、Query・Command の分離、依存する層の順序を検査する構成を比較できます。Handler の登録と Bus の生成規則は `.nx` で定義します。

## enum と match

[記事一覧](compiler/examples/cqrs-strict/article-query-repository.nx) では、[ArticleFilter](compiler/examples/cqrs-strict/article-filter.nx) で全件取得とタイトルの完全一致を区別します。`ArticleFilter.Title("")` は空文字のタイトルだけを選びます。

```nx
match (query.filter) {
  .All => { return this.all(); }
  .Title(title) => { return this.byTitle(title); }
}
```

全ての選択肢を 1 回ずつ記述します。値を使わない場合は `.Title(_)` と書けます。対象は 1 回だけ評価され、分岐後も使用できます。取り出した struct は分岐内で借用します。[最小の例](compiler/examples/enums/main.nx) は `mise run aot-enums` で検証できます。

値を持たない [TokenKind](compiler/examples/compiler-mini/token-kind.nx) は同じ型どうしで `==` と `!=` を使えます。コレクションには [Token](compiler/examples/compiler-mini/token.nx) のように enum をフィールドに持つ struct を格納します。enum を直接要素にする List・Map や自動 JSON 変換には未対応です。

## コンパイル時間と IR の再現性

```sh
mise run build
target/debug/naxus check examples/compiler-mini/main.nx --timings
target/debug/naxus compile examples/cqrs-strict/main.nx --timings -o out/cqrs.ll
(cd ../naxus-benchmarks && mise run bench-compile)
```

`--timings` を付けると、読み込みと構文解析、依存解決、意味解析、IR 生成、書き出しの所要時間と合計をマイクロ秒単位で標準エラーに表示します。`check` は意味解析までです。`bench-compile` はリリース版で予備実行後の 11 回の中央値を表示します。プロセス起動や外部ツールでの最適化・リンクは含みません。各回に全体をビルドします。

### 差分ビルド

通常の `naxus compile` は LLVM IR を一括出力します。開発時に実行ファイルを作り直す場合は、下記の[分割 AOT](#分割-aot) を使います。現時点のドライバは Python スクリプトです。`naxus build` は未実装です。

#### 一括 IR と AST のキャッシュ（実験機能）

```sh
target/debug/naxus compile examples/compiler-mini/main.nx --incremental --timings
mise run check-incremental
(cd ../naxus-benchmarks && mise run bench-incremental)
(cd ../naxus-benchmarks && mise run bench-incremental-scale)
```

`bench-incremental-scale` は 100・500・1,000・5,000 ファイルの DI ツリーを一時生成し、末端の 1 ファイルを編集して、通常・差分・変更なしの各 IR を比較します。リリース版のビルド後に `(cd ../naxus-benchmarks && mise run bench-incremental-scale -- --steps 64)` で各メソッドの加算を 8 回から 64 回に変更できます。

`--incremental` を付けると作業ディレクトリの `.naxus/cache/v2/` に、エントリと DI 配置ごとの成功結果を保存します。変更なしのときは保存済み IR を出力し、編集時は内容が同じファイルの AST を復元してプログラム全体を検査します。依存情報・IR・AST を別々に保存し、再利用した AST は書き直しません。旧形式の v1 は読み込みません。キャッシュは削除しても再生成できます。`check` はキャッシュを作りません。

`--timings` を併用すると、ヒット時は `cache hit`、再解析時は `cache miss` と AST 再利用数・解析数、字句解析・構文解析・復元の時間が表示されます。初回と編集時には照合・保存の負担で通常ビルドより遅くなる場合があります。設計と検証方法 を参照してください。

### 分割 AOT

```sh
mise exec -- cargo build --release --locked
target/release/naxus compile examples/bench/main.nx --emit-units 4 -o out/units
mise exec -- python3 scripts/split_build.py examples/bench/main.nx -o out/bench
mise exec -- python3 scripts/split_build.py examples/bench/main.nx --units 1 -O2 -o out/bench-release
mise run check-split
(cd ../naxus-benchmarks && mise run bench-split)
(cd ../naxus-benchmarks && mise run bench-split-runtime)
```

`bench-split` はコンパイラ起動からリンク完了まで、`bench-split-runtime` は生成したアプリの処理時間を比較します。後者は一時コピーで計測し、各実行の集計値を照合します。表示は中央値（ms）、中央絶対偏差（ms）、一括版に対する所要時間の増減率です。正の値ほど時間がかかります。

同じコマンドで再ビルドすると、`reused=4/4` のように再利用したオブジェクト数が表示されます。bench の実行時の終了コードは 8 です。macOS では mise の LLVM 20 と Xcode Command Line Tools を使います。

- 開発用の既定は直接分割（`--units 4 -O0`）です。実行速度を優先する場合は一括ビルド（`--units 1 -O2`）を推奨します。分割時のオブジェクトは `.naxus/cache/objects-v1/` に保存します。
- 直接分割（`--direct`）では Naxus がクラスを振り分けて `unit0.ll` から順に生成します。比較用の `--external` を指定すると一括出力に `llvm-split` を適用します。どちらも全体の意味解析を行い、最後に毎回リンクします。
- `--di-stack` は両方式で使用できます。`--incremental` は一括 IR を保存するため直接分割とは併用できません。従来の外部分割と組み合わせる場合は `--external --incremental` を指定します。
- 既定では使用した機能と C オブジェクト間の参照からランタイムを選び、前処理後の内容でキャッシュします。追加のランタイムが必要な場合は `--link runtime/naxus_rt.c --link runtime/naxus_list.c` のように、必要な入力をすべて指定します。

#### 並列度と配置を指定する

```sh
mise exec -- python3 -B scripts/split_build.py examples/bench/main.nx --units 4 --jobs 4 --parse-jobs 4 --partition di --cache-runtime --profile -o out/bench
mise run check-parallel
(cd ../naxus-benchmarks && mise run bench-parallel)
(cd ../naxus-benchmarks && mise run bench-graphs)
```

- `--jobs` は Clang の同時実行上限、`--parse-jobs` はファイル読込・字句・構文解析の並列度です。既定は各 1、指定は 1〜64 です。複数の Clang が同時にメモリを消費します。直接 `naxus compile` でも `--parse-jobs` を使えます。AST 永続キャッシュと並列解析の併用には未対応です。
- 直接分割の `--partition hash|di|calls` はクラス名ハッシュ（既定）、DI 依存の深さ優先順、直接呼び出し箇所の多い依存先を優先した深さ優先順を選びます。後二者は試験用です。同じ配置・分割数で並列度だけを変えてもオブジェクトは再利用できます。
- `--cache-runtime` は runtime 配下の C ファイルをプリプロセスし、展開結果が一致したオブジェクトを再利用します。リンクは毎回実行します。
- `--profile` は内部工程と Clang time trace を記録します。work_read / work_lex / work_parse と optimizer / codegen は並列処理の累積時間です。経過時間は front / split / objects / link / total を参照してください。ThinLTO のリンク中の処理は link に含まれます。

追加の[性能測定](#性能測定)では `bench-parallel` で並列度、`bench-runtime-cache` で変更なしのビルド、`bench-build-memory` でビルド中のプロセスグループの合計 RSS を確認できます。

#### 直接分割で ThinLTO を試す

```sh
mise exec -- python3 scripts/split_build.py examples/bench/main.nx --direct --thinlto -O2 -o out/bench
mise run check-thinlto
(cd ../naxus-benchmarks && mise run bench-thinlto)
```

`--thinlto` は直接分割専用です。`--direct` は省略できます。コンパイル時に各単位の LLVM ビットコードを保存し、リンク時に単位をまたぐ最適化と機械語生成を行います。`bitcode reused=3/4` はリンク前の再利用数です。リンカー側の機械語キャッシュは別途管理されます。macOS では Apple のリンカーを使います。ほかの環境向けの LLD 経路は未検証です。

`bench-thinlto` では -O2 の一括・直接分割・直接分割＋ThinLTO を比較します。ビルドの `link` はリンク時の最適化を含みます。実行時間はアプリ内のループで測ります。

分割単位と検証範囲

## ジェネリックメソッドと型推論

通常の class で型パラメータを宣言できます。戻り型は明示します。

```nx
firstOr<T>(items: Slice<T>, fallback: T): T {
  if (items.length() == 0) { return fallback; }
  return items[0];
}
```

`this.firstOr(bytes.slice(0, 2), u8(0))` は引数から `T = u8` と推論します。型引数をすべて指定することもできます。戻り型にだけ現れる型は [記事の復号](compiler/examples/cqrs-strict/article-command-repository.nx) の `this.decodeRows<Article>(text, "create")` のように指定します。

`struct Box<T> { value: T; }` なら `new Box { value: 7 }` は `Box<int>` になります。具体型ごとに同じ実装を共有し、所有権と借用の規則も適用します。[実行例](compiler/examples/generic-methods/main.nx) は `mise run aot-generic-methods` で検証できます。

## 固定長配列と読み取り専用スライス

[6 バイトのパケット](compiler/examples/arrays/main.nx) を分解して再構築する例は `mise run aot-arrays` で実行できます。

```nx
let bytes: Array<u8, 3> = [u8(42), u8(129), u8(7)];
let copy = bytes;
copy[0] = u8(0);
let tail: Slice<u8> = bytes.slice(1, bytes.length());
console.log(tail[0]); // 129
```

`Array<T, N>` は独立した値です。`new Array<u8, 256> {}` は全要素をゼロで初期化します。要素は固定幅の数値または `boolean` で、配列 1 個の上限は 64 KiB です。引数は読み取り専用で、配列を返したり struct に格納したりできます。

`slice(start, end)` は終了位置を含まず、要素をコピーしません。スライスを変数に束縛した場合はブロック末尾まで、引数に直接渡した場合は呼び出し終了まで、元の配列を変更できません。スライスはローカル変数と引数に使えます。範囲外は静的に判定できればコンパイルエラーになり、実行時は [BoundsError](compiler/packages/@naxus/collections/bounds-error.nx) を送出します。

## 所有する値の戻りと文字列

メソッドは具体的な struct、`List<T>`、`Map<string, T>` を返せます。戻り型の推論と明示の両方に対応します。呼び出し側は受け取った値を所有し、コンパイラが解放処理を生成します。引数のコレクションは借用です。要素の変更はできますが、その引数自体を戻り値にはできません。

[小さなコンパイラ](compiler/examples/compiler-mini/main.nx) は `Lexer.tokenize(source: string): List<Token>` の結果を `Parser.parse(tokens: List<Token>): Expression` に渡します。文字列の `length()` と `charAt(i)` は Unicode スカラー値を単位にし、`byteLength()` は UTF-8 のバイト数を返します。範囲外の `charAt` は空文字列です。

### UTF-8 の位置と検索

[実行例](compiler/examples/strings/main.nx) の `"A日𐐀"` は 3 文字、8 バイトです。

```nx
let text = "A日𐐀";
let i = text.indexOf("日");        // 1
let cp = text.codePointAt(i);     // 26085
let offset = text.byteOffset(2);  // 4
let mid = text.scalarIndex(2);    // -1 （「日」の途中）
let part = text.substring(i, 3);  // "日𐐀"
```

`substring(start, end)` は開始位置を含み、終了位置を含まない所有文字列を返します。空区間も有効です。区間違反は静的に判定できればコンパイルエラー、実行時は `BoundsError`（code 2）になります。

`codePointAt` と位置変換は無効な位置で `-1` を返します。位置変換では末尾も有効です。`indexOf` は最初の文字位置を返し、該当なしは `-1` です。`contains`、`startsWith`、`endsWith` は真偽値を返します。空の検索語はどの文字列にも一致します。大文字小文字を区別し、Unicode 正規化は行いません。

| 検証コマンド | 確認する動作 |
|---|---|
| `mise run aot-ownership` | 入れ子の値の複製、初期化途中の例外、解放回数 |
| `mise run aot-returns` | 値の返却、借用の診断、直接返却とローカル変数経由の LLVM IR |
| `mise run aot-enums` | enum と match の分岐、複製、例外時の解放 |
| `mise run aot-generic-methods` | 型推論、具体型ごとの生成数、復号と構文解析時の解放 |
| `mise run aot-arrays` | 配列の独立性、借用、範囲外の例外、最適化前後のメモリ検査 |
| `mise run aot-io` | ファイル、ディレクトリ、文字コード、ハンドルの解放、短い読み書きと障害時のテスト |
| `mise run aot-strings` | UTF-8 の文字境界、検索、部分文字列、範囲違反と解放 |
| `mise run aot-compiler-mini` | 字句解析、構文解析、エラー位置 |
| `mise run aot-pg-isolated` | 専用の一時 DB で記事の作成、更新、取得、ロールバック |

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
cargo test -p naxus-syntax --test errors   # 診断メッセージの回帰（tests/errors.spec.rs）
```

**`cargo clean` は通常不要**です。字句・構文だけ触るときは `mise run check` で十分速いです。

## 新しい機能を試す

| コマンド | 確認できること |
|---|---|
| `target/debug/naxus check examples/interceptors/main.nx` | `mise run build` 後に、IR を出力せずに compile と共通の意味解析を実行 |
| `mise run check-determinism` | 別プロセスで生成した IR のバイト比較、計測と診断の確認 |
| `mise run check-examples` | 全サンプルのコンパイル、LLVM IR の検証、失敗例の診断 |
| `mise run aot-entries` | Interceptor、型付きエラー、トランザクション、DI の開始・終了。HTTP サーバーや DB の起動は不要 |
| `mise run aot-pg-isolated` | 一時 PostgreSQL でクエリと SQL 失敗時の rollback を実行。PostgreSQL の開発環境と Python 3 が必要 |

[App](compiler/examples/interceptors/main.nx) の `@UseInterceptor(AccessLog)` はリクエストごとに動きます。[Controller](compiler/examples/interceptors/user-controller.nx) の `@UseInterceptor(Audit)` はそのクラスのルートにだけ適用します。`/users/detail` では [Service](compiler/examples/interceptors/user-service.nx) が送出した `UserNotFound` を [NotFound.error](compiler/examples/interceptors/not-found.nx) が 404 に変換します。前処理は App → Controller → メソッド、正常時の `after()` と失敗時の `error()` は逆順です。

標準の [UseInterceptor](compiler/packages/@naxus/di/use-interceptor.nx) は `scope: "interceptor"` を宣言しています。通常の DI クラス全体や個別のメソッドにも指定できます。App・HTTP のクラス全体に付けた場合は従来どおり入口でだけ実行します。`@Transactional()` は引き続き入口専用です。

[FileService.read](compiler/examples/io/fallback/file-service.nx) は [FileFallback.error](compiler/examples/io/fallback/file-fallback.nx) でファイルがない場合だけ既定ファイルを読みます。変換結果の型は対象メソッドと一致する必要があります。[呼び出し元](compiler/examples/io/fallback/main.nx) は戻り値を受け取って次の行に進みます。変換に失敗すると呼び出し元に例外が伝わります。ロールバックが必要な失敗は入口まで伝えてください。

`target/debug/naxus graph examples/io/fallback/main.nx` で通常メソッドごとの適用順と型別の変換候補を確認できます。独自デコレータで直接呼び出しを合成する手順は [compose の例](compiler/examples/compose/use-interceptor.nx) を参照してください。

スキーマは [namespace Tables](compiler/examples/pg/schema/tables.nx) に `const users` として宣言し、利用するファイルで `Tables` を import します。[メソッド内の別名](compiler/examples/pg/pg-service.nx) と [修飾参照](compiler/examples/projection/main.nx) のどちらもコンパイル時に解決します。

### メソッドのオーバーロード

[UserService](compiler/examples/interceptors/user-service.nx) は `find(id: int)` と `find(email: string)` を定義します。呼び出し先は引数の個数と型の並びでコンパイル時に決まります。

```nx
let byId = this.users.find(1);
let byEmail = this.users.find("alice@example.com");
```

同じ名前・同じ引数型の並びで戻り型だけを変えるとコンパイルエラーになります。対象は `class` と `object` の固定引数の実行時メソッドです。

[NotFound](compiler/examples/interceptors/not-found.nx) は `error(e: UserNotFound)` と `error(e: Error)` を併用します。送出された struct に対してメソッド → Controller → App の順に探し、各階層では具体型が一致すればそちらを、なければ `Error` を選びます。引数なしの `error()` は失敗時の後始末を担当します。`mise run aot-entries` で通常の呼び出しと CLI・HTTP のエラー変換を確認できます。

### HTTP のルーティングを変更する

[Get](compiler/packages/@naxus/http/get.nx) と [Post](compiler/packages/@naxus/http/post.nx) は `describe()` で HTTP メソッド、パス引数、引数の渡し方を指定します。[HttpRouter](compiler/packages/@naxus/http/http-router.nx) の `matches` がリクエストと各候補を比較し、どれにも一致しなければ `fallback` が応答を作ります。

[ReportController](compiler/examples/routing/report-controller.nx) に付けた `@UseRouter(ReportRouter)` は、既存の `@Get("/list")` と独自の [Read](compiler/examples/routing/read.nx) の両方に適用されます。[ReportRouter](compiler/examples/routing/report-router.nx) は `GET /export` を `GET /list` の別名として扱い、未一致時は 410 を返します。複数の Controller をまとめる場合は `@HttpCompose()` と同じクラスに `@UseRouter(T)` を指定して全ルートに適用できます。

## `.nx` をコンパイルする

| 場所 | 役割 |
|------|------|
| [`examples/`](compiler/examples) | サンプルなどの `.nx` ソース |
| `out/` | コンパイル結果の `.ll`（`-o` 未指定時は入力パスをミラー。git 無視） |

**規約**

- **エントリは常に `main.nx`**。中身は `class App` のみ（`run()` が起動点）。
- **1 ファイル 1 クラス**。ファイル名は kebab-case（例: `sum-service.nx`）、クラス名は PascalCase（`SumService`）。
- 依存は **`import { SumService } from './sum-service.nx';`**。コンパイラは import をたどって読み込む。
- **コンパイル時 DI**: `App` と子スコープの入口から必要なクラスをコンストラクタの型で決定し、循環はコンパイルエラー。ランタイム DI コンテナはありません。
- **コンパイル時デコレータ** — [定義例](compiler/examples/compose/use-interceptor.nx) の `compose(target: MethodRef)` が `getDecorators()` で注釈を読み、`target.before(...)` と `target.after(...)` で直接注入した依存のメソッドを指定します。[適用例](compiler/examples/compose/main.nx) は `@UseInterceptor(Logger)` でクラスを、`@Around(Logger.open, Logger.close)` でメソッドを渡します。`mise run aot-compose` で通常・早期 return の実行順と戻り値を検証できます。生成コードは `out/examples/compose/arena.ll` の `@App_findAll` にあります。
- **DI スコープ**: 無指定はアプリ共有です。`@Scoped(HttpRequestScope)` のクラスには、同じスコープまたはアプリ共有の依存を注入できます。逆向き・兄弟間の直接注入は[ビルドエラー](compiler/examples/di-scopes/invalid/main.nx)です。`AppScope` を注入し、`this.appScope.withScope<HttpRequestScope>(s => { ... });` 内で `s.resolve<RequestHandler>().method()` と呼びます。`mise run aot-di-scopes` で[同時に開いた2つの子](compiler/examples/di-scopes/main.nx)の共有・分離・解放後の振る舞いを確認できます。
- **DI の配置（既定）**: アプリ共有分は 1 個のアリーナに載せ、`App.run()` 後に解放します。子は境界を開くたびに別のアリーナを確保し、同期ブロック末尾でその子だけを解放します。`naxus graph <main.nx>` は親と子を分けて表示します。`compile --di-stack` はスタック候補の親だけをスタックに載せます。
- **`console.log(x, …)`** — TypeScript と同様の **組み込み**（`import` 不要）。引数は **1 個以上の数値または `string`**。実体は [`runtime/naxus_rt.c`](compiler/runtime/naxus_rt.c)。**実行は `mise run aot`**（`lli` だけではランタイム未リンク）。
- **`Http.serve(port, this.<field>)`** — 組み込み入口。表層は [`packages/@naxus/http/`](compiler/packages/@naxus/http) の型 + Controller（**`handle(req: HttpRequest)`** → **`HttpResponse`**、`contentType` 含む）；**`Http.parseQuery`** / 同期 **`Http.get`**。床は [`runtime/naxus_http.c`](compiler/runtime/naxus_http.c)。POST body の **`Json.decode<Struct>(req.body)`**（`List` / `Map` フィールド MVP 含む）。JSON 配列そのものは **`Json.decode<List<Struct>>(text)`**（[`examples/json-list/`](compiler/examples/json-list)）。スモーク: **`mise run aot-http`**（0014 / 0017）。
- **`Kv.set(k, v)` / `Kv.get(k)` / `Kv.del(k)`** — 組み込みのプロセス内 **string → string** KV（のち std `Map` へ移行予定）。`get` は無いキーで空文字。実体は [`runtime/naxus_kv.c`](compiler/runtime/naxus_kv.c) + `naxus_rt.c`。スモーク: **`mise run aot-kv`**（[`examples/kv/`](compiler/examples/kv)）。
- **Postgres** — [Pg](compiler/packages/@naxus/db/README.md) が libpq を直接呼び出します。`from(table).select(...).many()` は SQL と行型をコンパイル時に確定し、PGresult を [PgRows](compiler/packages/@naxus/orm/pg-rows.nx) で List に変換します。DB アプリには libpq と rt、json、map、list の各ランタイムをリンクします。検証には `mise run aot-pg-isolated` を使います。[CLI](compiler/examples/pg) · [HTTP](compiler/examples/pg-http) · [CQRS](compiler/examples/cqrs-strict)
- **組み込み `Map` / `List`**（`import` 不要）— `new Map<string, Point> { ("k", { x: 1.0, y: 2.0 }) }`。`Map` は `size` / `set` / `get` / `has` / `delete` と `map[key]`。`List` は `length` / `reserve` / `add` / `remove` / `pop` / `at` と `list[i]`。読み書きはコピーで、既存変数を追加しても元の値は独立して使える。`list.add(new Article { ... })` のような直接生成した一時値は、所有資源が直下の非 nullable な文字列だけなら再複製を省く。`get` と `at` の欠落は `null`、添字の欠落と空の `pop` は停止する。macOS arm64 の開発 SDK の Debug・Release は [標準ライブラリの Map](compiler/standard/map/map-store.nx) を使う。単独のランタイムには [Map の C 版](compiler/runtime/naxus_map.c) と [List](compiler/runtime/naxus_list.c) がある。スモーク: **`mise run aot-map`**（exit **225**）。設計は adr 0034。

**よく出るエラー（`!> …`）**

| メッセージの例 | 対処 |
|----------------|------|
| `コンストラクタの型 X がプログラムにありません` | 表示される `import { X } from './….nx';` をそのファイルに追加 |
| `import を解決できません` | 相対パス・`.nx` 拡張子・ファイルの有無を確認 |
| `import { Foo } は … と一致させてください` | kebab ファイル名に対応する PascalCase 名で import |
| `DI グラフに循環があります: A → B → A` | ctor 依存の輪をどこかで切る |
| `console.foo は未対応` | 組み込みは **`console.log(...)` のみ**（引数 1 個以上） |
| `path:行: …` | そのファイルの該当行の構文を修正 |

[`examples/main.nx`](compiler/examples/main.nx):

```ts
import { GreetingService } from './greeting-service.nx';

class App {
  constructor(private greeting: GreetingService) {}

  run() {
    return this.greeting.text();
  }
}
```

[`examples/greeting-service.nx`](compiler/examples/greeting-service.nx) に `class GreetingService`（`string` を返すメソッド）を定義。[`examples/sum-service.nx`](compiler/examples/sum-service.nx) は `double` + `console.log` の追加例。

## 言語（現状）

- `import { Name } from './file.nx';` / **`struct`**（データ専用・フィールドのみ）/ **`class`**（DI + メソッド）/ **`object`**（`new` + 状態 + メソッド）/ `constructor(private x: Type)` / `this.field.method()`
- **`console.log(expr, …);`** / **`Http.serve(port, this.field);`** / **`Kv.set` / `Kv.get` / `Kv.del`** / **`new Map<…> { … }`** — 組み込み（クラス用 `import` とは別）
- **`object`** — `new Counter { count: 0.0, label: "a" }` でヒープに確保し、所有者は一つです（移動・自動解放は下の規則に従う）。フィールドは private で、メソッド内の `this.f` だけで扱います。数値・真偽値・`string` のフィールドは更新でき、`struct` / `List` / `Map` / `object` のフィールドは `new` 後に置き換えられません。`return this;` のチェーン結果は受け手の借用です。`object` をコンストラクターに注入することはできません。例では `class Scorer` が `object Tally` を引数に受け取ります。ジェネリック `object` は実行時の値にはせず、ファクトリの戻りを同じ式で読めます（[`examples/generic-factory/`](compiler/examples/generic-factory)）。`struct` に `object` を置くことは未対応です。[`examples/object/`](compiler/examples/object) と `mise run aot-object`。ADR 0033 / 0035
- **所有権と自動解放** — 所有する `struct` / `List` / `Map` / `object` の `let b = a;` はムーブで、以後の `a` の参照はコンパイルエラーです。所有する一時値は式の終了時、ローカルはスコープ終了時（早期 `return`・ループの各反復を含む）に解放します。非コピー型のフィールドを借りるローカルがある間は所有元を移動できません。`List` と `Map` の添字はコピーなので、取り出しても元を移動できます。ADR 0032 / 0034
- 文・式: `let` / `return` / `if` / C 風 `for`、`//` コメント
- 整数は `u8`、`i32`（`int`）、`u32`、`i64`、`u64`、浮動小数点数は `f32` と `double` です。型の変換は `u8(word >> 40)` のように明示します。[ビット演算の例](compiler/examples/numeric/main.nx) は `mise run aot-numeric` で実行できます。リテラル **`"..."`** と **`string`** 戻り値・ローカル（MVP）あり。コンストラクタの型名は **クラス型のみ**（DI 用）。**`struct`** は **`new Point { … }`** / **`p.field`**。**ジェネリック struct**（`struct Box<T> { … }`、`new Box<Point> { … }` → 単態化 `Box_Point`）では初期値から型引数を推論できます。[`examples/generics/`](compiler/examples/generics) と `mise run aot-generics`。メソッド仮引数は **`p: Point`**（参照渡し）または **`a`**（暗黙 `double`）。
- **フィールド展開** — `struct Wrapped<Row> { ...Row: Box<_>; }` は `Row` の各フィールド名と順序を保ち、`_` を元の型で置換します。`...Row;` は型もそのまま展開します。重複した名前や展開元が struct でない場合はコンパイルエラーになります。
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
| `mise run aot-http` | [`examples/http/main.nx`](compiler/examples/http/main.nx) + curl（GET `/` → `hello`） |
| `mise run aot-bench` | [`examples/bench/main.nx`](compiler/examples/bench/main.nx) — 1..10000 の和 **50005000**（`$?` は **8**＝下位8ビット）＋ `time` |
| `mise run aot-kv` | [`examples/kv/main.nx`](compiler/examples/kv/main.nx) — DI + set/get/overwrite/del（stdout **`2`**、exit 0） |
| `mise run pg-init` | `users` テーブル + テスト行（`user=postgres` / `dbname=postgres`） |
| `mise run aot-pg` | `127.0.0.1:5432` のテスト用 Postgres で [`examples/pg/main.nx`](compiler/examples/pg/main.nx) を実行（`pg-init` が `users` のデータを初期化）。コンパイルだけなら `mise run nx-pg` |
| `mise run aot-struct` | [`examples/struct/main.nx`](compiler/examples/struct/main.nx) — `Point` を **`GeometryService.lengthSq(p: Point)`** に参照渡し（exit **25**） |
| `mise run aot-generics` | [`examples/generics/main.nx`](compiler/examples/generics/main.nx) — **`new Box<Point>`** 経由で `lengthSq`（exit **25**） |
| `mise run aot-destructure` | [`examples/destructure/main.nx`](compiler/examples/destructure/main.nx) — **`分割代入`**（exit **25**） |
| `mise run aot-map` | [`examples/map/main.nx`](compiler/examples/map/main.nx) — 組み込み **`Map`** + Point/`lengthSq`（exit **225** = 200+25） |
| `mise run aot-object` | [`examples/object/main.nx`](compiler/examples/object/main.nx) — `object` のチェーン・ムーブ・入れ子の解放（stdout **`final`**、exit **15**） |

計算ベンチは HTTP や `console.log` なしの **ループ・DI のみ**（戦略メモ の「ベンチ／計算ループ」）。[`examples/sum-service.nx`](compiler/examples/sum-service.nx) は同型の小さなデモ（N=3）。

## 次のステップ

- Alpha 公開後の M25.6 では、生成コードと実行性能を比較しながらコンパイラの内部構造を整理します。
- M26 以降の計画では、Naxus Frontend（仮）から M24 の HTTP API を通じて PostgreSQL を使うアプリを開発します。

## `.gitignore`

[gitignore.io](https://www.toptal.com/developers/gitignore?templates=windows,macos,linux,visualstudiocode,rust) のテンプレートから生成しています。

### Naxus 製の部分構文解析器

[compiler-mini/self](compiler/examples/compiler-mini/self/README.md) は実行ディレクトリの `input.nx` を読み、Unicode スカラー値で数えたトークン範囲と子を ID で参照する構文木を出力します。自身の実装全件を解析できます。import、enum、struct、class、object、デコレータ、型引数、生成式、添字、代入、for、throw、match などを扱います。正式な言語検査には引き続き `naxus check` を使います。

- `mise run check-parser-project` で隣接する単体テストと `spec/` の外部仕様テストを Debug・Release で実行します。
- `mise run check-self-hosting -- --tokens-only` で構文木に依存せず EOF までの種類と範囲を検査します。
- `mise run check-self-hosting` でパーサーと Naxus 製コンパイラの入口から到達する全ソースと固定例を Rust 版に照合します。Debug・Release に加え、AddressSanitizer と確保数の検査を行います。
- `mise run check-self-hosting-generated` で Git の Alpha 固定入力 10 ファイルと固定シードの生成例 1,000 件を追加します。
- `mise run check-bootstrap` で [Naxus 製コンパイラ](compiler/README.md) の依存解決、診断と生成 IR の実行結果を確認します。
- macOS arm64 で `mise run check-bootstrap-stages` を実行し、隔離した SDK を使って Stage 2・3 の IR、オブジェクト、実行ファイルと共通例を比較します。
- [`bench-self-hosting`](#性能測定) でファイル読み込み後の字句・構文解析を 100 回反復し、トークンの文字列保持方法と List の配置による時間・プロセス最大 RSS の違いを測ります。解放不要な struct は連続配置できるため、対応する runtime/naxus_list.c を使ってください。

## 性能測定

[測定用リポジトリ](https://github.com/naxus-lang/naxus-benchmarks)をこのコンパイラと同じ階層にクローンします。`perf`、`perf-*`、`bench-*`、`test-perf` は `naxus-benchmarks` 直下で実行します。コンパイラの通常のビルドとテストにこのリポジトリは不要です。

```sh
cd ../naxus-benchmarks
mise trust
mise install
mise run test-perf
mise run perf-quick
mise run perf-compare -- HEAD --quick
```
