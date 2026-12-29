# Desktop の共通処理

開発 SDK の非公開 Native モジュールです。要素と購読の寿命、通知、配置、入力、編集履歴、描画命令の生成を担当します。OS 固有の値は `../runtime/naxus_macos_core.h` の接続で変換します。

`../scripts/bootstrap/build-workspace.py` の `prepare_desktop_core` が作業先に `naxus.toml.in` を `naxus.toml` として配置し、`src` と同じ SDK の `@naxus/reactive/reactive-policy.nx` を組み合わせます。外部ソースに依存する公開モジュールはソース配布となるため、静的ライブラリ用のオブジェクトが必要なこのモジュールだけ、購読判定のソースを同じプロジェクト内に配置します。共有ファイルは SDK のコードをそのまま使用します。

独立実行は naxus-benchmarks の `benchmarks/desktop-core/check.sh` から行います。作成した作業先の `desktop-core` では、同じ SDK で `naxus test` と `naxus test --release` を再実行できます。
