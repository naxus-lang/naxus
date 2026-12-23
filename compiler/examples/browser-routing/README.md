# ブラウザのルーティング

Naxus 製の開発 SDK を使い、このディレクトリで `naxus dev` を実行します。表示された URL を Chrome で開きます。

- [ヘッダー](app/app.html)のリンクでホームとプロフィールを切り替えます。表示名は画面のローカル値なので離脱すると消えます。
- [ホーム](features/home/home-component.nx)のボタンは型付き引数で `/articles/123` へ移動します。記事のボタンは現在の履歴をホームに置き換えます。
- `/articles/45?from=home` の直接表示と再読み込みでは、[記事画面](features/article/article-component.nx)に 45 と home が表示されます。`/articles/abc` は未定義画面になります。

[ルート表](app/app-routes.nx)で各機能のルート型と表示画面を対応付けます。[アプリの入口](main.nx)は外枠だけをマウントします。深い URL からも同じ JS を読み込めるよう、[index.html](index.html) にルート相対のパスを指定します。

[ルーティング仕様](https://github.com/naxus-lang/naxus-docs/blob/main/packages/router.md)
