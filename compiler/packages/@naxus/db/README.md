# PostgreSQL と libpq

アプリで `PgSettings.conninfo()` を定義し、エントリで PgSettings を import します。サービスには `constructor(private pg: Pg)` で接続を注入します。[Pg](pg.nx) の @Lifecycle が接続を開閉するため、旧 PgAdapter の import と注入は削除してください。[CLI の例](../../../examples/pg/main.nx)を参照してください。

[PgQuery](pg-query.nx) は `from(table).select(...).many()` の式内で SQL と行型に展開されます。静的なテーブル名の二重引用符はエスケープします。列名はスキーマのフィールド名です。動的な値には `boundRowsAs<T>(sql, param)` の $1 を使います。SQL 全体を受け取る API には信頼できる文を渡してください。

`queryRows<T>` と `boundRowsAs<T>` は List<T> を直接返します。JSON を必要とする既存コードには `query` と `boundRows` が使えます。SQL の NULL は JSON の null になります。旧 PgConnection.open の戻りはローカルで使用し、必要ならメソッドの引数に渡します。close 後の scalar と二度目の close は -1 を返します。

結果の `List` は独立した所有値です。使い捨てなら式の終了時、`let rows = …many();` なら所有者のスコープ終了時に、各行と文字列を含めて自動解放します。`mise run nx-pg` は DB に接続せずコンパイルできます。