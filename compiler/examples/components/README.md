# 都市名検索の親子コンポーネント

Naxus 製開発 SDK の `naxus dev` をこのディレクトリで実行し、表示された URL を開きます。Node.js は不要です。

二つの入力欄は同じ `SearchInputComponent` です。初期値は空文字と「大阪」です。左の入力欄に「京」を入力すると、親の `searchFirst` が呼ばれ、コンソールに検索語が出ます。各ボタンで、画面で共有する入力イベントの累計、各欄で編集中の文字列、アプリ共有の発行元から各欄が受け取った通知の累計を順に確認できます。累計の単位は入力イベントです。都市の件数や得点の計算は含みません。

- `main.nx` の `mount<SearchComponent>("search")` が画面を生成します。
- `features/search/search.html` で親が入力を渡し、子の通知を受け取ります。
- `SearchService` は画面の `SearchScope` に属し、`SearchEvents` はアプリ全体で共有されます。
- `features/search/lifetime.test.js` は実ブラウザ試験でのみ読み込みます。別々の画面を生成し、子の破棄と再生成を100回繰り返します。製品の JS に試験用の操作は公開しません。

リポジトリのルートで `python3 -B compiler/scripts/bootstrap/test-templates.py "$DEST"` と `python3 -B compiler/scripts/bootstrap/test-browser.py "$DEST"` を実行します。`DEST` は開発 SDK の展開先です。
