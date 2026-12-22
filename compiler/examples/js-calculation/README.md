# JavaScript で得点を集計する

1 から 5 までの整数を順に加算し、偶数だけを 2 倍にします。期待する出力は `21` です。

[開発版 SDK](../../../README.ja.md#naxus-製開発版のワークスペース) の絶対パスを `DEST` に設定し、このディレクトリで実行します。

```sh
"$DEST/bin/naxus" check
"$DEST/bin/naxus" build
node out/debug/main.mjs
```

[main.nx](main.nx) はメソッド呼び出し、条件分岐、ループ、整数の剰余を使います。生成された ES Module は単独で読み込めます。
