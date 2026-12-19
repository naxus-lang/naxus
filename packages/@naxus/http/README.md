# HTTP（表層 .nx / 床 C）

- **表層**: `HttpRequest` / `HttpResponse`（`contentType` 空なら `text/plain`）、デコレータ **`Get` / `Post` / `Controller` / `HttpCompose`**（各 `*.nx` に `@decorator()` 定義）、任意で `HttpMatch` / `HttpResponses`（手書きルータ用）。
- **組み込み**: `Http.serve` に加え **`Http.parseQuery(query) -> Map<string,string>`**、同期 **`Http.get(url) -> string`**（`http://host:port/path` MVP）。
- **ルーティング（推奨）**: アプリ class のメソッドに `@Get("/path")` 等。compile-time handler が `handle(req)` を合成。
- **入口（MVP）**: 組み込み **`Http.serve(port, this.controller)`** — `import` 不要。のち std パッケージへ移す場合も、形は同じ。
- **実装**: [`../../../runtime/naxus_http.c`](../../../runtime/naxus_http.c)（AOT でリンク）。Controller の **`handle(req: HttpRequest) -> HttpResponse`** を C が呼ぶ。

例: [`../../../examples/http/`](../../../examples/http/)