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

開発 SDK の [`@naxus/http-client`](../http-client/main.nx) から `SignInHttps`、`FormField`、`JsonReply`、`PublicJson` を読み込めます。認証用のホスト、ポート、パスは API の設定で固定します。`SignInHttps.postForm` に渡すフォームは符号化後 16 KiB までです。`postForm` と `getJson` は証明書と接続名を検証し、転送を追跡しません。通信全体の期限は 5 秒、応答ヘッダーは 32 KiB、JSON 本文は 256 KiB までです。

呼び出し元で `JsonReply.error` が空で `status` が 200 の場合だけ本文を使います。本文や認証情報をログに残さないでください。[呼び出し例](../../../scripts/bootstrap/fixtures/outbound/probe.nx)と[隔離試験](../../../scripts/bootstrap/test-outbound.py)を参照してください。
