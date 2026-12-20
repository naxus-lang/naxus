# naxus-syntax CHANGELOG

## Unreleased

- `parse_source_file`、`load_program`、`resolve`、`check` と `naxus_syntax::di` の既存の入口を維持し、[構文解析・ロード・意味解析の実装](README.md)を機能別に分割。
- `analysis::analyze_program` と `analysis::analyze_file` が返す `CheckedProgram` から、元の宣言と変換後の情報、検査済みのオーバーロードのシンボルを参照可能に。
- 構文エラーの列を保持し、複数の DI スコープ違反の診断順を安定化。深い再帰や長い演算・メソッド連鎖で解析の深さの上限を超えた場合は、該当位置に「構文の入れ子が深すぎます」と報告。

## v0.1.0（タグ `naxus-syntax-v0.1.0`）

LSP 着手前の安定 API スナップショット。

### 公開入口

- `parse_source_file` — 単一 `.nx` ソース
- `load_program` — `main.nx` から import 閉包
- `resolve` — compile-time DI
- `check` — 意味解析（変数・メソッド・`console.log`・二項演算）
- `Diagnostic` — 構造化診断（`Display` で CLI 互換文言）

### 互換

- `MethodCall` / `Variable` に任意 `SourceSpan`（LSP 向け・段階導入）
- 破壊的変更は次タグの minor 以上で示す（adr/common/0003）
