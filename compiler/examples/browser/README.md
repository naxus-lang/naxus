# ブラウザで都市名を検索する

M26.1.4 の Naxus 製開発 SDK を使います。[main.nx](main.nx) がイベントの登録と表示を担当し、[search.nx](search.nx) が部分一致した都市の得点を合計します。検索側はブラウザを使いません。

## 手元で試す

[自己ビルド手順](../../../README.ja.md#naxus-製開発版のワークスペース)で作成した SDK の絶対パスを `DEST` に指定し、このディレクトリで実行します。

```sh
"$DEST/bin/naxus" check
"$DEST/bin/naxus" build
python3 -m http.server 8000 --bind 127.0.0.1
```

ブラウザで [検索画面](http://127.0.0.1:8000/) を開きます。確認後は Ctrl+C で静的配信を終了します。[index.html](index.html) が `<script type="module" src="./out/debug/main.mjs"></script>` で生成物を直接読み込みます。Release を確認するときは `build --release` を使い、読み込み先を `./out/release/main.mjs` に変更します。

| 操作 | 表示される合計 |
|---|---:|
| 初期表示、空入力、クリア | 70 |
| 京 | 30 |
| 東京 | 10 |
| 札幌 | 0 |

## 実装と試験

[Browser](../../packages/@naxus/browser/browser.nx) をコンストラクタに注入します。`onInput("query", this.render)` と `onClick("clear", this.clear)` は引数なしで戻り値が `void` のメソッドを登録します。入力値はイベント発生時に読み取ります。クリア時は値の変更後に明示的に再表示します。

リポジトリのルートから実行します。

```sh
python3 -B compiler/scripts/bootstrap/test-js.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-browser.py "$DEST"
```

前者は Native と JS（照合用 Node.js）で同じ検索処理を実行し、型検査や依存制約も確認します。後者は一時的なループバック配信と個別のプロファイルを使い、Chrome または Chromium をヘッドレスで実行します。実行ファイルは `--chrome` または環境変数 `CHROME` で指定できます。実ブラウザが見つからなければ試験は失敗します。
