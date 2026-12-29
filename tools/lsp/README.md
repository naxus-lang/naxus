# naxus-lsp

Naxus 用の言語サーバーと VS Code・Cursor 用の拡張です。解析には [Naxus](../../README.ja.md) の自己ホスト SDK が必要です。

## VS Code / Cursor で使う

1. Apple Silicon Mac で [SDK の導入手順](../../README.ja.md) に従い、mise で SDK を導入します。
2. プロジェクトで `mise which naxus` と `mise which naxus-lsp` を実行し、同じ SDK の bin 以下を指していることを確認します。
3. 拡張機能の「VSIX からインストール…」で同じリリースの `naxus-0.1.0.vsix` を選びます。信頼できるプロジェクトをフォルダーで開き、`.nx` を開きます。制限モードでは言語サーバーを起動しません。

拡張は `naxus.languageServerPath` の絶対パスを優先し、未設定時はフォルダーごとに `mise which naxus` の隣の `naxus-lsp` を使います。mise で CLI が見つからない場合は PATH を検索します。SDK を更新したら「Naxus: Restart Language Server」を実行してください。起動先は「出力」の Naxus で確認できます。

## M32.2.3 の解析経路

以下は開発版の動作です。[公開済みの alpha.2](https://github.com/naxus-lang/naxus/releases/tag/v0.1.0-alpha.2) では診断に文書版が付きません。ローカルで作成した Developer Preview も同じ版を表示することがあるため、比較時はビルド元のコミットとアーカイブの SHA-256 も記録します。

Rust サーバーは JSON-RPC、開いた文書と未保存の本文、Unicode スカラー位置と UTF-16 位置の変換、診断配信を担当します。定義、補完、ホバー、引数ヒント、診断には同じ SDK の `bin/naxus-editor` と `lib/naxus-editor-v2` が必要です。欠落時は初期化でエラーを返します。Rust のブートストラップ用シードだけでは利用できません。SDK の bin に置いたサーバーは別の SDK を探索しません。

[AnalysisInput](../../compiler/src/driver/analysis-input.nx) が対象ファイルから CLI と共通のマニフェスト、依存解決と入口の選択を行い、[FrontEnd](../../compiler/src/driver/front-end.nx) に渡します。所属と入口を特定できない場合は対象ファイルを単独で扱います。エディタのフォルダー登録順は使いません。未保存の依存先も権限を制限した一時ファイルと元のパスを組にして渡します。

既定は単発です。macOS では同じ SDK に `bin/naxus-daemon` と `lib/naxus-daemon-v1` があれば、`NAXUS_DAEMON=fresh` で常駐、`reuse` で字句・構文解析結果と[ワークスペースの公開条件](../../compiler/README.md)の再利用も選べます。通信の再利用には文書ディレクトリ単位で最大 4 子プロセスを保持します。通信失敗時だけ同じ SDK の単発解析に再試行し、正常に届いた言語エラーはそのまま返します。
子プロセスに渡す環境変数は設定済みの `PATH`、`HOME`、`TMPDIR`、`LANG`、`LC_ALL`、`LC_CTYPE`、`SystemRoot` です。

開くたびに文書 ID を割り当てます。依存先だけの編集や保存でも解析世代を更新し、送信直前に世代と文書を照合します。同じ URI・版で開き直しても最初の結果を通知します。[実際の送信キューを使う試験](src/server/diagnostics.test.rs) では配信途中の編集、遅れたエラーと消去も検査します。

解析器が実パスを返す場合も、開いている文書の URI と版を保ちます。URI が一致しない場合に限り、同じ解析時点で実パスが一意に一致する文書を探します。構文エラーの位置計算と import 先の警告にも、その文書の未保存の本文を使います。複数の別名が同じ実パスを指す場合は、任意の文書に振り分けません。

診断要求が成功しても、解析器が返した警告を読み取ります。パス、行、列、理由と任意の `span` に続く `warning` はその1件だけを重要度2にします。`source` の列だけで成功した場合は診断がありません。import 先の警告はそのファイルに配信し、修正後は空の一覧で消去します。特殊化したメソッドの違反は定義側を指し、解析器が理由に含めた呼出位置も表示します。

## 開発と回帰試験

`tools/lsp` から実行します。`sdk` は同じ変更から作った自己ホスト SDK の絶対パスです。Cargo のビルド出力を直接試す場合だけ `NAXUS_ANALYZER` で解析器の絶対パスを指定できます。

```sh
cargo build --locked
python3 -B scripts/check-analyzer.py
python3 -B scripts/check-analyzer.py --sdk "$sdk"
for mode in off fresh reuse; do
  NAXUS_DAEMON="$mode" NAXUS_ANALYZER="$sdk/bin/naxus-editor" cargo test --locked
  NAXUS_DAEMON="$mode" python3 -B scripts/test-lsp.py "$sdk/bin/naxus-lsp" "$sdk"
  NAXUS_DAEMON="$mode" python3 -B scripts/test-analysis.py "$sdk"
  NAXUS_DAEMON="$mode" python3 -B scripts/test-delivery.py "$sdk"
  NAXUS_DAEMON="$mode" python3 -B scripts/test-language.py "$sdk"
done
python3 -B ../../compiler/scripts/bootstrap/test-daemon.py "$sdk"
```

- [test-analysis.py](scripts/test-analysis.py) の `--issue 50` は複数ルートと保存・再オープン、`--issue 56` は CLI との診断照合、HTTP テンプレート、web と web-pg を検査します。常駐モードで `--require-daemon` を付けると、検査専用コピーで単発版の起動を記録して失敗させ、常駐経路だけの結果を確認できます。
- [test-delivery.py](scripts/test-delivery.py) は SDK の一時コピーで、入口のない文書とワークスペース外の文書を単独時と登録順の異なる複数ルートで比較します。実際の解析結果を保留して同じ URI・版で開き直し、古いエラーや消去が届かないことを検査します。常駐時は応答済みの子を停止し、同梱の単発解析での再試行と常駐の再開も確認します。
- [test-language.py](scripts/test-language.py) は入力途中のメンバー、参照、view、型、`offsetOf` 等の補完と、例・テスト・診断の従来の期待を検査します。補完だけなら `--completions` です。CLI と一致しても、借用、NativeHandle、テストの非公開メンバーなど従来の期待を満たさなければ全体は失敗します。[隔離導入試験](../../.github/scripts/release/test-m25.py) も自己ホスト SDK で上記の標準入出力試験と全言語試験を3モードで実行します。
- [test-generation.py](../../compiler/scripts/bootstrap/test-generation.py) は [縮小入力](../../compiler/scripts/bootstrap/semantic_diagnostics.py) を使い、CLI・単発解析・常駐解析の位置、理由、重要度と未保存編集を照合します。診断中に生成処理へ入ると失敗します。
- [check-analyzer.py](scripts/check-analyzer.py) は Cargo 依存とソース、SDK の実行ファイルとハッシュ、解析器を除いた場合のエラーを検査します。公開済みの旧 SDK はこの開発版の検証対象に含みません。
- [test-web-sdk.py](../../compiler/scripts/bootstrap/test-web-sdk.py) は移行した HTTP と PostgreSQL の例を自己ホスト SDK でビルドし、一時ポートと専用 PostgreSQL で検査します。

## VSIX の作成と検証

Node.js 24 と Python 3 を使います。配布物に Node.js やネイティブバイナリは含めません。

```sh
cd editors/vscode
npm ci --ignore-scripts --no-audit --no-fund
npm run package
cd ../..
python3 -B scripts/check-vsix.py
NAXUS_ANALYZER="$sdk/bin/naxus-editor" python3 -B scripts/test-lsp.py target/debug/naxus-lsp "$sdk"
```

macOS では VS Code と Cursor のアプリ本体に対しても試験できます。次のコマンドは一時ディレクトリに mise の SDK と VSIX を導入し、エディタごとに独立したプロファイルを使います。末尾に `code` または `cursor` を指定すると片方だけを実行できます。

```sh
python3 -B scripts/test-editor.py ../../compiler/out/dist/naxus-0.1.0-preview.1-macos-arm64.tar.gz editors/vscode/naxus-0.1.0.vsix
```

## 関連

| リポジトリ | 役割 |
|-----------|------|
| [naxus](../../README.ja.md) | SDK のコンパイラとエディタ用解析器 |
