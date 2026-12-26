# Store で都市を検索する

M26.2.6 の Naxus 製開発 SDK を使います。このディレクトリで `naxus dev` を実行し、表示された URL を開いてブラウザのコンソールを確認してください。Node.js は不要です。

- 入力欄の子が文字列を親に渡します。親は `Store<SearchState>` に `SetQuery` を送ります。クリアすると空文字を送ります。
- 親は初回と変更時に検索語、都市の ID と名前、件数を順に出力します。「京」は東京と京都の2件です。「東京」から「大阪」へ切り替えると、検索語と一覧が変わり、同じ件数は再出力されません。
- 子の確認ボタンは現在の検索語と購読中の件数を出力します。クリア後は空文字と3件になります。入力欄も空になります。
- 画面には検索語、件数、都市一覧を表示します。外部 HTML の `@if` で空表示を切り替え、`@for (city of results; track city.id)` で同じ ID の行を維持します。同じ同期処理内の表示変更はマイクロタスクでまとめ、入力済みの文字列は再設定しません。

[検索機能](features/search/)に Scope、State、Action、Selector、入力欄、外部 HTML、[実ブラウザ試験](features/search/store.test.js)をまとめています。[main.nx](main.nx) は[親子コンポーネントの例](../components/main.nx)と同じです。State の登録一覧はありません。

実ブラウザ試験の各行は、入力、書き込み回数（入力 value、検索語、件数、data-query）、Selector の評価・値の変化・親への通知（各配列は検索語、一覧、件数の順）です。初期表示は書き込みだけを記録します。「東京」から「大阪」への変更で書き込みは `[0,1,0,1]` になります。このとき一覧の `ul` と件数のテキストノードは維持され、東京の行だけが大阪の行に替わります。

リポジトリのルートから開発 SDK の展開先を `DEST` に指定して実行します。

```sh
python3 -B compiler/scripts/bootstrap/test-templates.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-browser.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-dev.py "$DEST"
```

## macOS の実証版

M31.1.1 は Apple Silicon Mac の開発 SDK が対象です。Web は従来どおり [main.nx](main.nx) から起動します。Native 用には [desktop-main.nx](desktop-main.nx) を隔離先の main.nx とし、同じ features/search の .nx 6件と .html 2件を使います。naxus.toml から target = "js" を外すと既存の Native 対象になります。

開発 SDK を [build-workspace.py](../../scripts/bootstrap/build-workspace.py) で作成し、隣接する naxus-benchmarks で次を実行します。

```sh
export NAXUS_SDK=/absolute/path/to/development-sdk
python3 -B benchmarks/desktop-city/run.py --manual
```

初期表示、京、大阪、札幌、クリアの順に検索件数は3、2、1、0、3件になります。確認ボタンは現在の検索語と件数を端末に出力します。実証版のため入力内容もログに出ます。日本語変換中の操作は[実機確認手順](https://github.com/naxus-lang/naxus-benchmarks/tree/48049cf376f785cc3f1171f1e67f30ad44a972b2/benchmarks/desktop-city)で別に記録します。
