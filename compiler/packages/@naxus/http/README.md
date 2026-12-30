# HTTP（表層 .nx / 床 C）

- **表層**: `HttpRequest` / `HttpResponse`（`contentType` 空なら `text/plain`）、デコレータ **`Get` / `Head` / `Post` / `Put` / `Delete` / `Controller` / `HttpCompose`**（各 `*.nx` に `@decorator()` 定義）、任意で `HttpMatch` / `HttpResponses`（手書きルータ用）。
- **組み込み**: `Http.serve` に加え **`Http.parseQuery(query) -> Map<string,string>`**、同期 **`Http.get(url) -> string`**（`http://host:port/path` MVP）。
- **ルーティング（推奨）**: アプリ class のメソッドに `@Get("/path")` 等。compile-time handler が `handle(req)` を合成。
- **入口（MVP）**: 組み込み **`Http.serve(port, this.controller)`** — `import` 不要。のち std パッケージへ移す場合も、形は同じ。
- **実装**: [`../../../runtime/naxus_http.c`](../../../runtime/naxus_http.c)（AOT でリンク）。Controller の **`handle(req: HttpRequest) -> HttpResponse`** を C が呼ぶ。

例: [`../../../examples/http/`](../../../examples/http/)

## 自己ホスト版の Native HttpServer

- HEAD は @Head で経路を明示します。本文相当の長さを返し、本文を送信しません。
- Http.setCookie(name, value, httpOnly) に加え、第3引数に [CookieOptions](cookie-options.nx) を渡せます。削除時の Http.clearCookie(name, options) にも同じ設定を渡します。maxAge は秒数で、0はセッション Cookie を表します。空の domain は Domain を省略します。
- Http.redirect(path) は同一オリジンのパスへ空本文の302を返します。Http.redirect(path, key, value) は復号済みの値を1回だけ符号化してクエリに追加します。パスとキーはアプリで決めてください。
- 応答を送る前に Location と個別の Set-Cookie を要求ごとに構築します。構築に失敗すると500になり、作成済みの行も送信しません。

## 要求中の外向き通信

開発 SDK では `@naxus/http/outbound` から `SignInHttps`、`FormField`、`JsonReply`、`PublicJson` を読み込めます。認証用の固定先には `SignInHttps` の `postForm` または `getJson` を使用します。呼び出し元でエラーを確認し、本文や認証情報をログに残さないでください。[利用例と制限](https://github.com/naxus-lang/naxus-docs/blob/main/packages/http.md#認証先への-https-送信)と[隔離試験](../../../scripts/bootstrap/test-outbound.py)を参照してください。
