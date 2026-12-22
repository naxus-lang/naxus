# JavaScript ES Modules

[自己ビルド手順](../../../README.ja.md#naxus-製開発版のワークスペース)で作成した M26.1.1 開発版 SDK のディレクトリを `DEST` に指定し、このディレクトリで実行します。

```sh
"$DEST/bin/naxus" check
"$DEST/bin/naxus" build
node out/debug/main.mjs
```

[設定ファイル](naxus.toml) の `target = "js"` により、[main.nx](main.nx) から ES Module を生成します。Node.js は実行確認に使います。標準出力は `Hello, Naxus!` の1行です。

この例ではローカル変数を使ってあいさつを組み立てます。文字列の連結には `heap` を宣言します。JS の `console.log` はホストが提供するため、`os` は必要ありません。

[得点集計の例](../js-calculation/README.md)では、整数演算、分岐、ループ、メソッド呼び出しを使います。
