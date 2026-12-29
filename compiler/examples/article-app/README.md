# PostgreSQL の記事をブラウザで編集する

開発 SDK の `packages/@naxus/browser/http-client.nx` と `runtime/js/nxHttp*.mjs`、更新済みの `nxBound.mjs` が必要です。macOS で PostgreSQL の開発ツールと Chrome を用意し、compiler ディレクトリで実行します。

```sh
python3 -B scripts/bootstrap/test-article.py "$SDK" --serve
```

表示されたローカル URL から sample を選ぶか、同じ URL の末尾に `/articles/sample` を付けて開きます。タイトル・概要・本文を編集して保存し、再読み込みで確認できます。別タブから同じ記事を先に保存すると、古い版の保存時に下書きと最新版が並びます。最新版を使うか、最新版の版番号を採用して下書きを手動で修正し、改めて保存します。画面離脱・再読み込みで未保存の入力は消えます。

起動時に専用の一時 PostgreSQL と [既存の記事 API](../cqrs-strict/http/article-controller.nx) を用意します。開発用のローカルサーバーがビルド済み画面と同一オリジンの `/api/articles`、`/api/articles/:slug`、`/api/articles/update` を仲介します。サンプルは英数字の slug を使います。既存 API の status は予約済みです。Ctrl+C で終了すると DB は削除されます。認証や本番配信は含みません。

## 結合試験

パス要素の検査は `python3 -B scripts/bootstrap/test-http-segment.py "$SDK"` で実行します。PostgreSQL は不要です。ルーターが正規化する前の値を一時コピーの入力欄から渡し、Chrome で送信件数、解決後のパス、クエリ値の復元を Debug・Release の両方で確認します。

一覧だけを検査する場合は `python3 -B scripts/bootstrap/test-article.py "$SDK" --list-only` を実行します。PostgreSQL を起動せず、Chrome で同じ slug が 2 件ある応答を受けたときに旧一覧とエラーを表示し、その後の正常な応答や空一覧に切り替わることを確認します。次のコマンドでは更新と復旧も検査します。

```sh
python3 -B scripts/bootstrap/test-article.py "$SDK"
```

専用の Chrome プロファイルで一覧、直 URL、再読み込み、入力拒否、DB 制約違反、送信前と確定後の切断、競合、取消、404 を確認します。応答が失われた場合は再取得まで保存を止め、版と内容を照合します。同じ内容を他者が保存した場合に要求者を特定する保証はありません。
