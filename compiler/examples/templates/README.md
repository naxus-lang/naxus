# 外部テンプレートの型検査

Naxus 製開発 SDK を使って、このディレクトリで実行します。

```sh
naxus check
naxus build
```

[検索機能](features/search/)に [画面の宣言](features/search/search-component.nx)、[テンプレート](features/search/search.html)、[行の型](features/search/city.nx)をまとめています。入力欄の `#keyword` から `keyword.value` を `string` と推論し、`search(value: string): void` と照合します。

`[value]="query"` を `[value]="count"` に変更すると、どちらのコマンドも HTML 内の `count` の位置で `input.value expected string, got int` を報告します。元に戻すと検査が通ります。テンプレートは `templateUrl` で相対指定します。埋め込みの `template` はエラーです。

この例で検証するのは型と参照です。生成する JS にテンプレート描画とイベント登録は含まれません。実際に DOM を操作する例は [browser](../browser/) にあります。
