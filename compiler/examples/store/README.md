# Store で都市を検索する

M26.2.4 の Naxus 製開発 SDK を使います。このディレクトリで `naxus dev` を実行し、表示された URL を開いてブラウザのコンソールを確認してください。Node.js は不要です。

- 入力欄の子が文字列を親に渡します。親は `Store<SearchState>` に `SetQuery` を送ります。クリアすると空文字を送ります。
- 親は初回と変更時に検索語、都市の ID と名前、件数を順に出力します。「京」は東京と京都の2件です。「東京」から「大阪」へ切り替えると、検索語と一覧が変わり、同じ件数は再出力されません。
- 子の確認ボタンは現在の検索語と購読中の件数を出力します。クリア後は空文字と3件になります。この例では入力欄への書き戻しや結果の DOM 更新を行いません。

[検索機能](features/search/)に Scope、State、Action、Selector、入力欄、外部 HTML、[実ブラウザ試験](features/search/store.test.js)をまとめています。[main.nx](main.nx) は[親子コンポーネントの例](../components/main.nx)と同じです。State の登録一覧はありません。

リポジトリのルートから開発 SDK の展開先を `DEST` に指定して実行します。

```sh
python3 -B compiler/scripts/bootstrap/test-templates.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-browser.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-dev.py "$DEST"
```
