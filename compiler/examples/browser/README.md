# ブラウザで都市名を検索する

M26.1.6 の Naxus 製開発 SDK を使います。[main.nx](main.nx) がイベントの登録と表示を担当し、[search.nx](search.nx) が部分一致した都市の得点を合計します。検索側はブラウザを使いません。

## 手元で試す

[自己ビルド手順](../../../README.ja.md#naxus-製開発版のワークスペース)で作成した SDK の絶対パスを `DEST` に指定し、このディレクトリで実行します。

```sh
"$DEST/bin/naxus" check
"$DEST/bin/naxus" dev
```

表示された URL（既定は [http://127.0.0.1:4200/](http://127.0.0.1:4200/)）を開きます。`dev --port 0` で空きポートを選択できます。終了は Ctrl+C です。Node.js は不要です。

[index.html](index.html) は `./out/debug/main.mjs` を直接読み込みます。例として [search.nx](search.nx) の京都を 20 点から 25 点に変更して保存すると、同じタブが自動的に再読み込みされ、合計が 75 点、「京」の結果が 35 点になります。確認後は 20 点に戻します。エラーの詳細は端末に表示され、直前の正常な画面を維持します。修正後の再読み込みで入力はリセットされます。

Source Map は開発サーバーの JS 応答ヘッダーから参照します。再読み込み用スクリプトは配信時の HTML に追加します。Release 用のアプリは `build --release` で生成し、公開用 HTML から `./out/release/main.mjs` を参照します。

| 操作 | 表示される合計 |
|---|---:|
| 初期表示、空入力、クリア | 70 |
| 京 | 30 |
| 東京 | 10 |
| 札幌 | 0 |

## .nx の位置で停止する

`"$DEST/bin/naxus" debug --stdio` で専用の Chrome と開発サーバーを起動します。`ready` が届いたら次の1行を送ります。

```json
{"id":1,"command":"break","file":"main.nx","line":10,"column":46}
```

入力欄に「京」を入力します。`paused` が届いたら `{"id":2,"command":"stepInto"}` で `Search.sum` に入ります。次の停止中に `{"id":3,"command":"variables","frame":0}` を送ると引数 `query` を確認できます。`{"id":4,"command":"continue"}` で計算を再開します。終了は `{"id":5,"command":"quit"}` です。

## 実装と試験

[Browser](../../packages/@naxus/browser/browser.nx) をコンストラクタに注入します。`onInput("query", this.render)` と `onClick("clear", this.clear)` は引数なしで戻り値が `void` のメソッドを登録します。入力値はイベント発生時に読み取ります。クリア時は値の変更後に明示的に再表示します。

リポジトリのルートから実行します。

```sh
python3 -B compiler/scripts/bootstrap/test-js.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-browser.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-dev.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-debug.py "$DEST"
```

`test-js.py` は Native と JS（照合用 Node.js）で同じ検索処理を実行し、型検査や依存制約も確認します。`test-browser.py` は単発の読み込みを、`test-dev.py` は開発サーバーでの編集と復旧を同じタブで検査します。`test-debug.py` は CLI 経由の停止、ステップ、変数取得、再開を確認します。ブラウザ試験は一時プロファイルで Chrome または Chromium をヘッドレスで実行します。実行ファイルは環境変数 `CHROME` で指定できます。実ブラウザが見つからなければ試験は失敗します。
