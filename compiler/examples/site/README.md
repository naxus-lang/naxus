# ドキュメント検索とコード例

Naxus 製開発 SDK を使い、このディレクトリで `naxus dev` を実行して表示された URL を開きます。Node.js や外部 API は不要です。公式サイトの用途を参考に、6 件の記事と 3 つのコード例を使います。

1. 「Store 一覧」で検索すると「Store 入門」「テンプレート」の順に並びます。「一覧 Store」に変更すると、同じ 2 件が元の順に戻ります。タイトルと概要を対象に、空白区切りの全語に一致する記事を選び、先頭語をタイトルに含む記事を優先します。英字は ASCII の大小を区別しません。
2. 配色とコード例を変更しても検索条件が残ります。基本構文とコレクションは `App.run()` の中で使う文、クラスはファイル全体の例です。いずれも Native で 42 を出力します。
3. 「紹介」を開いてから戻ると、配色とコード例を保ったまま全件表示に戻ります。再読み込みではダークと基本構文に戻ります。検索語や選択を履歴やストレージに書き込みません。

## 構成

[入口](main.nx)は外枠をマウントし、[ルート表](app/app-routes.nx)は機能側のルート型を画面に対応付けます。各機能に外部 HTML、コンポーネント、Action、State、ブラウザ試験を置いています。

- [検索](features/search/)は画面スコープの検索語を購読します。[検索処理](features/search/document-search.nx)は通常の Naxus クラスです。画面の初期化時に検索用の索引を作り、検索結果の ID からコンポーネントが表示行を組み立てます。
- [表示設定](features/appearance/)はアプリ共有です。外枠の `data-theme` と切り替えボタンが必要な値を個別に購読します。[配色](index.html)は通常の CSS で適用します。
- [コード例](features/examples/)は選択した ID だけを共有し、表示行をコンポーネントで生成します。行番号をキーとして、コードをテキストで表示します。

## 検証

リポジトリのルートで `DEST` に開発 SDK の絶対パスを指定します。ヘッドレス Chrome を使います。必要に応じて `CHROME` に実行ファイルを指定します。

```sh
python3 -B compiler/scripts/bootstrap/test-site.py "$DEST"
python3 -B compiler/scripts/bootstrap/measure-site.py "$DEST" /tmp/naxus-site.json
```

試験用の変更は一時コピーと試験サーバーの応答に限定します。測定はアプリのビルドをすべて終えてから実行します。[測定条件と Wasm への引き渡し](https://github.com/naxus-lang/naxus-docs/blob/main/compiler/template-ir.md#検索表示設定コード例の統合)も参照してください。
