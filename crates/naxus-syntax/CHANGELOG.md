# naxus-syntax CHANGELOG

## Unreleased

- **内部のみ**: `src` を `ast/`, `diagnostic/`, `lex/`, `parse/`, `program/`, `sem/` に分割。公開 API（`parse_source_file`, `load_program`, `naxus_syntax::di` 等）は変更なし。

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