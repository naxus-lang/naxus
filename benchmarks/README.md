# Naxus の統合性能測定（M20.5・M20.6）

コンパイラのルートから実行します。Rust と LLVM はルートの mise 設定、Python は 3.9 以上の標準ライブラリを使います。macOS では Xcode Command Line Tools の clang と otool も使います。計測はほかのビルドと重ねず、同じ電源条件で行ってください。

日常の回帰確認は Naxus 単体で行います。`mise run perf-quick` は現状値を記録します。変更前との比較には `mise run perf-compare -- HEAD --quick` を使います。ほかの言語のツールは不要です。

```sh
mise run test-perf
mise run perf-quick
mise run perf-calibrate -- --quick --runs 11
mise run perf-compare 96431cc
mise run perf
mise run perf-history
```

- `perf-quick` は bench と compiler-mini を各 3 回、`perf` は全 8 入力を各 11 回測定します。単独実行は基準値の記録用です。
- `perf-calibrate` は同一バイナリを独立した作業ディレクトリで交互に測定します。同一条件でも揺れる指標を確認できます。
- `perf-compare` はローカル Git の指定コミットを一時領域へ展開し、現作業ツリーと両方を release でビルドします。信頼できるリビジョンを指定してください。チェックアウト、作業ツリーの編集、cargo clean は行いません。過去版の Cargo 出力は `out/perf/cargo/<SHA>` に置きます。
- `out/perf/results/<UTC日時>/report.md` に中央値、`report.json` に生データ、入力のハッシュ、ツールチェーン、実行条件、判定基準、バイナリのハッシュを保存します。出力は Git 管理外です。履歴比較は同条件の過去レポートの target を基準にします。

```sh
mise run perf -- --against "out/perf/results/<UTC日時>/report.json"
mise run perf-compare -- 96431cc --quick --runs 11 --strict
```

過去レポートとの比較では環境、入力、測定コード、回数、規模の一致を検査します。CPU 負荷や温度までは再現できないため、変更の判定には同時期の交互比較を優先します。比較の両側に現在の入力、stdlib、packages を使い、C ランタイムは各リビジョンのものを使います。M20 の CLI、出力 ABI、依存解決スクリプトに対応するリビジョンが対象です。

## 通常 5 言語と全 8 言語の実行ファイル比較（M20.6）

比較対象は 8 言語に固定しています。通常比較（standard）は Naxus、C、C++23、Rust、Go を測ります。全言語比較（all）は TypeScript、C#、Java を加えます。明示的な部分集合（custom）は `perf-languages` の `--languages` で指定します。履歴と JSON の suite で区別できます。

```sh
# 通常比較
mise install go@1.26.12
mise run perf-languages
mise run perf-languages -- --sizes 100 1000 --runs 3 --keep

# 全言語比較。通常比較のツールに以下を追加
mise install dotnet@10.0.405 npm:typescript@5.9.3 node@26.15.0 java@graalvm-community-25.0.2
mise run perf-languages-all
mise run perf-languages-all -- --sizes 100 --edits

# 個別に確認
mise run perf-languages -- --languages java --sizes 1000 --runs 3 --keep
```

mise タスクは選択した言語の追加ツールだけを有効化します。初回の .NET ランタイムパック取得にはネットワーク接続が必要です。macOS での TypeScript には codesign が必要です。必要なツールが PATH にある場合は `python3 -B benchmarks/languages.py --compiler .` で通常比較、`--all` 追加で全言語比較を実行できます。処理が失敗した場合は、その言語を省かずにエラーを返します。

各言語で同じ 4 分木を作り、1 ファイルに 1 ノードを配置します。ノード番号と子の結果を足し、1 から `--steps`（既定 8）までを加算します。ルートでは `(値 × 33 + 17) & 2147483647` を `--rounds`（既定 100 万）回計算します。定数畳み込みやインライン化を許す合成負荷です。Naxus は DI の解決・初期化も含み、他言語の実装は静的な関数呼び出しです。一般的なアプリケーションや同一の DI フレームワークの性能比較には使えません。

| 言語 | 実行ファイル完成までに含める工程 |
|---|---|
| Naxus | release 版 naxus の起動、IR 生成、必要な C ランタイムの選択、clang -O2 でのコンパイルとリンク |
| Rust | 1 crate に include! で取り込み、rustc --edition=2024 -O でコンパイルとリンク |
| Go | 1 パッケージを go build。全ビルドごとにモジュール名を変え、標準ライブラリのキャッシュは再利用 |
| C | #include で 1 翻訳単位にまとめ、clang -O2 でコンパイルとリンク |
| C++（`cpp`） | #include で 1 翻訳単位にまとめ、clang++ -std=c++23 -O2 でコンパイルとリンク |
| TypeScript | tsc の strict 型検査と JS 出力、Node.js SEA によるランタイム同梱、macOS の署名 |
| C# | dotnet publish -c Release。対象 OS・CPU の .NET を含む自己完結型の単一ファイル。起動時にネイティブライブラリを展開する場合がある |
| Java（`java`） | GraalVM Community 25.0.2 の javac で全ソースをクラスに変換し、native-image --no-fallback -O2 で実行ファイルを生成 |

Java は 1 ファイルに 1 クラスとし、ファイル数が多い場合も扱えるよう javac にソース一覧を渡します。計測範囲は javac の起動からネイティブリンク完了までです。JVM 上の JIT 実行と区別してください。変更なしと編集後も両コマンドを実行します。

**測定条件**　入力生成、ツール導入、Naxus コンパイラ自体のビルド、dotnet restore は除外します。各回で新規の一時ディレクトリを使い、測定順を巡回させます。標準は 100 ファイルで、予熱 1 回を除く 3 回の中央値です。大規模な動作確認では `--warmups 0 --runs 1` も選べます。`--edits` は初回から Naxus の差分機能を有効にし、変更なしと末端の初期値を 1 増やした再ビルドも測ります。全言語で同じビルドコマンドを各条件で繰り返し、再利用範囲はツールに委ねます。

単独の実行ファイルを空のディレクトリへコピーし、終了コードと標準出力を Python の計算値と照合します。検証後のプロセス実行時間には起動、計算、出力、終了を含み、別実行で最大 RSS を測ります。TypeScript と C# のサイズにはランタイムが含まれ、実行時には JIT が動作し得ます。初回展開時間や OS の共有ライブラリ容量は比較対象外です。

出力は `out/perf/languages/<UTC日時>/report.md` と `report.json` です。`--keep` は最終計測の full の実行ファイルを同じディレクトリの `<ファイル数>/<言語>/App` に残します。各言語の絶対値を表示し、同一コンパイラ向けの回帰判定は適用しません。

## Naxus 単体で測っている時間とメモリ

| 指標 | 範囲 |
|---|---|
| build_ms / build_bytes | CLI 起動から実行ファイル完成までの実時間とサイズ。ランタイムのコンパイル、リンクを含みます |
| check_ms / full_ms | CLI 起動から意味解析完了 / 一括 IR 出力まで。Rust のビルド時間は含みません |
| hit_ms / edit_ms | キャッシュ作成後の変更なし / 数値式 1 件の編集後。cache hit、parsed=1、IR の一致・変化を検査します |
| full.* など | --timings の工程別時間。CLI 起動と LLVM の時間は含みません |
| object_ms / link_ms | clang -O2 のオブジェクト生成 / 事前コンパイルしたランタイムとのリンク |
| process_ms / runtime_ms | 通常の実行ファイルの起動から終了まで / 計測用入口で 100 回予熱後の反復処理全体 |
| compiler_rss_bytes / runtime_rss_bytes | 別の実行で wait4 が取得した単一プロセスの最大 RSS。一括 IR 生成時 / 反復ドライバ実行時 |
| max_frame_bytes | clang の .su が得られた場合の生成 IR 内の最大単一関数フレーム。呼び出し全体の最大スタックは未計測です |
| allocations / allocated_bytes / heap_peak_bytes | 別ビルドの track-alloc が捕捉した予熱込みの確保回数、累計、ピーク。終了時の残量も検査します |
| ir_bytes / object_bytes / binary_bytes | IR、オブジェクト、通常の実行ファイルのサイズ。オブジェクト未定義シンボルと実行ファイルの動的依存も記録します |

bench と compiler-mini は 10,000 回、Article と allocators は 1,000 回反復します。通常の入口の終了コード、ドライバの戻り値と出力を検査します。Article は cqrs-strict の Article 型を使い、メモリ上で 100 件の作成、更新、参照を繰り返す負荷です。合成 DI は生成した実行ファイルの終了コードを検査します。cqrs-strict は pg_config と libpq を使用してリンクし、DB 接続を避けるため実行しません。hit_ms と edit_ms は IR までの工程診断です。変更後の実行ファイル完成時間は言語比較の --edits で確認します。

## 大規模入力

```sh
mise run perf -- --scale-only --sizes 10000 50000 --runs 3
mise run perf -- --scale-only --sizes 1000 5000 --steps 64 --shared
```

既定は 100、1,000、5,000 ファイルの到達可能な 4 分木で、各メソッドは 8 回加算します。末端 1 件を編集します。`--shared` では同じ総ファイル数の中に全末端が参照する Provider を作り、そこを編集します。direct_callers は編集先を直接 import するファイル数です。1 万、5 万、10 万はそれぞれ大規模、超大規模、限界試験の目安です。行数、依存数、編集先の違いも確認してください。1 コマンドのタイムアウトは原則 600 秒です。

## 判定方法

各測定で最初の 2 回を除き、比較時は順序を毎回反転します。RSS は最大 5 標本です。サイズ・確保量・依存は個別に検査します。[thresholds.json](thresholds.json) は順に警告率（%）、要調査率（%）、増加量の下限（ms または bytes）です。`--rules` で別ファイルを指定できます。初期値は調査を始める目安で、速度低下の許容量はまだ確定していません。

- MEASURED は単独計測、OK は検出条件に該当しない結果です。
- コンパイル時間は絶対差の下限を超え、かつ警告率以上になると調査対象です。実行時間は増加すべてを対象にします。
- 比較時は 5 標本以上で、ペア差の中央値が下限と中央値絶対偏差の 2 倍をともに超え、8 割以上のペアが増加したときに WARN または REVIEW を出します。履歴比較では両群の中央値絶対偏差の和の 2 倍を使います。標本不足や揺れが大きい場合は RECHECK とし、再測定します。
- 確保回数・量、各サイズ、未定義シンボルや動的依存の追加は直接 REVIEW とします。`--strict` は比較で REVIEW があればレポート保存後に終了コード 2 を返します。自動判定だけでは原因や統計的有意性を確定できません。

## ビルドが重くなる条件（Naxus・Rust）

```sh
mise run perf-stress
mise run perf-stress -- --types 128 --nodes 12 --warmups 1 --runs 5
mise run perf-history
```

通常の 8 言語比較から独立して、同じ処理系で条件を変えたときの負荷を測ります。Rust と Cargo、フル LTO が使える clang とリンカが必要です。Cargo はローカル依存だけを使います。入力生成、コンパイラ構築、ロックファイル作成を計測から外し、反復ごとに新しいディレクトリを作って測定順を反転します。既定は予熱 1 回、本測定 3 回です。

| 条件 | 計測する差 |
|---|---|
| reuse / many | 同じ数の構造体を定義し、同じ回数だけジェネリックメソッドを呼びます。1 型の再利用と全型の使用を比較します。各呼び出しでは型のサイズを足して 8 回演算します。型の数と実際の機械語の複製数は一致するとは限りません。 |
| derive | Rust の many に Debug、Clone、Copy、PartialEq、Eq、Hash の自動導出を追加します。外部の手続きマクロや build.rs の時間は含みません。 |
| lto | many に Rust の fat LTO、または clang の full LTO を指定します。Rust の標準ライブラリと Naxus の C ランタイムでは最適化対象の範囲が異なります。 |
| fan / chain | 入口以外のノード数を固定し、末端 1 個をほかの全ノードから共有する構造と直列依存を測ります。形状ごとに計算結果を検算します。 |

依存グラフは Naxus の DI、Rust の単一クレート内のモジュール、Rust の Cargo によるノードごとのクレートに分けます。Naxus は `--incremental`、rustc は `-C incremental`、Cargo は release プロファイルで incremental を有効にします。各処理系とも最適化レベル 2 です。full は初回、unchanged は再実行、root は入口だけの変更、bottom はその後に末端だけを変えた結果です。Cargo の変更なしではビルド済みの実行ファイルを再利用できます。Naxus の IR キャッシュがヒットしても clang は毎回実行します。

`out/perf/stress/<UTC日時>/report.md` の倍率は同一処理系内の中央値の比です。実行ファイルは単体で検算し、起動を含む実行時間と実行時ピーク RSS を別々に測ります。`report.json` は各回のコマンド時間（Naxus は IR と clang）、サイズ、検算値、環境と測定コードのハッシュを保存します。分離後は `python3 -B benchmarks/stress.py --compiler /path/to/naxus-compiler --out /path/to/results` で実行できます。

## 別リポジトリへの分離

`benchmarks/` を移し、コンパイラの mise 環境で `python3 -B /path/to/benchmarks/perf.py --compiler /path/to/naxus-compiler --quick` を実行できます。出力先は `--out` で変更できます。既存の scripts/di_tree.py、split_build.py、track-alloc.c/.h はコンパイラ側を参照します。分離後の単体テストは環境変数 `NAXUS_COMPILER` でコンパイラのルートを指定します。LSP 計測は含みません。

## M21 のスレッド測定

`mise run perf-threads -- --runs 11` は 1・2・4・8 ワーカーで同じ入力を実行し、中央値、ピーク RSS、実行ファイルサイズと各回の値を `out/perf/threads.json` に記録します。別名で保存するには `--out` を指定します。ビルドは -O2、最初の 1 回は RSS 計測と結果検査に使い、時間集計から除きます。

compute は 65,536 要素を 4 周し、各要素で 256 回の剰余計算を行います。local は要素ごとに 1 回加算し、shared は同じ Atomic に Relaxed で 1 回加算します。1 ワーカーでは呼び出し元で実行します。spawn は指定本数の空に近い子を生成し、暗黙 join します。いずれもプロセス起動と終了を含むため、spawn の差を pthread_create 単体の時間としては扱えません。

## M22 の測定

`mise run perf-async -- --runs 5` は同じ測定基盤で即時完了、2 件が各 8 回中断、64 件が各 2 回中断、64 件が 1〜64 回ずつ中断、所有値を持つ子の失敗を分けて測ります。前二者は 1 万回、残りは 1,000 回を反復します。成功時は各結果と合計を検算し、失敗時は終了値 1 を確認します。失敗の測定にはエラー報告も含みます。別ビルドで未解放の確保がないことを確認します。同じ回数の空の中断は除去できるため、回数の異なる staggered も測ります。最適化で定数化できる例のため、実 I/O の待ち時間を表す数値ではありません。

非同期未使用時は `mise run perf-compare -- 144049f --sizes 100 --runs 11` で比較します。旧版で新しい構文は解析できないため、非同期の負荷はこの比較に含めません。

## 非同期処理の言語別測定

```sh
mise run perf-async-languages
mise run perf-async-languages -- --languages naxus rust go --cases staggered --sizes 2 64 --rounds 1000 --runs 5
mise run perf-history
```

M22.5 の比較元となる M22 の協調実行を測ります。既定は Naxus、C++、Rust、Go、TypeScript、C# の 6 言語で、各 2 件・64 件の子を一括で起動し、全件を回収します。immediate は中断なし、yield は全員が 8 回、staggered と mapped は子ごとに 1〜件数回だけ中断します。mapped では Naxus の入力 List の作成、可変長の Task.all、結果 List の読み出しも計測します。他の 5 言語は staggered と同じ実装を再測定します。各回で同じ整数演算を行い、各子の結果を入力順に検算し、反復全体の合計も Python 側で照合します。Naxus では複数の子が中断する場合に、生成 IR に再開用の分岐があることも確認します。

| 言語 | 実行方式 |
|---|---|
| Naxus | 全ケースで通常の CLI の __naxus_user_main を直接呼ぶ（List を使えるよう M22.5.1 で変更）、clang -O2、Task.all と Task.yield |
| C++（`cpp`） | clang++ -std=c++23 -O2 -pthread、標準コルーチン、単一スレッド上の FIFO で再開 |
| Rust | Cargo release、Tokio 1.54.1 の current_thread、spawn と yield_now |
| Go | GOMAXPROCS=1、goroutine と WaitGroup、Gosched |
| TypeScript | tsc と Node.js SEA、Promise.all とマイクロタスク |
| C# | .NET Release 自己完結型、単一スレッドの FIFO 同期コンテキスト、Task.WhenAll と Task.Yield |

Go、TypeScript、Node.js、.NET は既存の言語比較と同じ mise のバージョンを使います。Rust の依存は同梱の Cargo.lock で固定し、初回に取得します。NuGet 復元、依存取得、入力生成と Naxus コンパイラの構築は計測から除きます。各条件で実行ファイルを 1 回作り、単独で起動できることを検証します。ビルド時間は参考値で Rust は Tokio のコンパイルも含みます。スレッド数の指定はアプリケーションの実行並列度を対象とし、GC やランタイムの補助スレッドは含みません。

各プロセスで 100 回予熱し、1,000 回反復します。既定では 6 標本で開始順を回し、6 言語が 1 回ずつ先頭になります。予熱後の反復時間と起動・予熱・出力を含む全体時間を分けます。ピーク RSS は別プロセスで計測します。`--sizes` は 1〜256、`--warmup` は 0 以上、`--rounds` と `--runs` は正の整数です。中央値と生データを `out/perf/async-languages/<測定ID>/report.md` と `report.json` に保存します。

定数の最適化、JIT、タスクの生成・回収方法、実行基盤の違いを含むため、切り替え 1 回のコストや実 I/O の速度には換算できません。Naxus 固有の失敗時解放や確保量の検証には引き続き `mise run perf-async` を使用します。

### M22.5 のイベント処理

```sh
mise run perf-async-languages -- --cases timer file socket cancel --sizes 8 --warmup 5 --rounds 50 --runs 6
```

通常の比較は immediate、yield、staggered、mapped です。上記の 4 条件は明示して実行します。子ごとに処理後の値とバッチ合計を照合します。

- timer は 1 ms の待機です。OS とランタイムのタイマー分解能を含みます。
- file は用意した ASCII ファイルを毎回開いて 4,096 バイト読み、長さを確認します。ページキャッシュの影響を含みます。
- socket は事前に接続した Unix socketpair を子ごとに継承し、片端から 1 バイト書いて反対側で値を確認します。接続の作成やネットワーク往復は含みません。C++ はファイルと同じ方式のワーカー、Rust は spawn_blocking、Go は syscall、Node は fs、C# は Socket を使用します。
- cancel は C++ の std::stop_source とトークンの確認、Naxus・TypeScript・C# の要求と状態確認、Go の Context の終了確認、Rust の pending タスクの中止と回収です。各処理の費用が違うため、実行中の I/O の回収時間とは区別してください。

C++ の比較実装は外部ライブラリを使いません。timer は各子の起動時に単調時計で期限を設定し、期限順に sleep_until で待ちます。file と socket は最初の依頼時に子の数と 4 の小さい方の本数だけワーカーを起動し、全反復で再利用します。ファイルはバイナリで開き、ASCII の長さと EOF を検査します。UTF-8 の妥当性は検査しません。最後のワーカー終了待ちも反復時間に含めます。C++ だけを測る例は `mise run perf-async-languages -- --languages cpp --cases file --sizes 8 --warmup 5 --rounds 50 --runs 18` です。

Naxus の測定ホストは、生成した CLI の入口を置き換えて反復します。ワーカーを使うプログラムでは、予熱の前に実行範囲を開始し、全反復後にワーカーの終了を待ってから時計を止めます。予熱 0 回の場合は初回のワーカー生成も反復時間に含みます。以前のランタイムとの比較では、実行範囲の API がない版は従来どおり各呼び出しで回収します。

`mise run check-m225` では別に 101 回のタイマー超過時間、CPU 時間、1,024 件の登録領域、早着・遅着・重複通知を確認できます。

### 非同期ランタイムの変更前後を比較する

`mise run perf-async-runtime` は現在の Naxus の結果を測ります。変更前後を比較するときは、同じイベント ABI を持つ変更前の runtime ディレクトリを保存してから実装を変更してください。

```sh
baseline=$(mktemp -d)
cp -R runtime "$baseline/"
# ランタイムを変更した後に実行
mise run perf-async-runtime -- --baseline "$baseline/runtime" --runs 21
```

同じコンパイラが生成した IR を両方のランタイムにリンクします。2 回予熱し、標本ごとに実行順を入れ替えます。プロセス起動とビルドは反復時間に含みません。中央値を表示し、全標本、実行ファイルのサイズと入力のハッシュを `out/perf/async-runtime/<測定ID>/report.json` に保存します。個別に実行する場合は `--cases lines park` のように指定できます。

| 条件 | 1 回の処理 | 標本あたりの反復数 |
|---|---|---:|
| timer | 8 件の 1 ms 待機 | 50 |
| file | 8 件の 4,096 バイト読み込み | 100 |
| socket | 8 組の socketpair で 1 バイトずつ送受信 | 500 |
| cancel | 8 件の中止要求と状態確認 | 5,000 |
| lines | 32 KiB の通常ファイルから 2,048 行を列挙し、各行の内容を検算 | 3 |
| park | 1,024 件のタイマーを順次登録し、各登録で実行キューを確認してから全件を中止・回収 | 10 |

park のみ C からランタイムを直接呼びます。実行可能な子を一つ残しておくため、期限を待つ時間は含みません。各子がちょうど一度だけキューに戻ることを検査します。異なる条件間の時間は直接比較できません。

## M23 のイベント配信

- `mise run perf-reactive-languages` は direct と fanout を 0・1・8・64 購読者で比較します。1 反復は 256 回の発行です。動的な登録表や RxJS は使いません。Naxus はローカル Subject と直接のメソッド呼び出し、ほかの言語は静的な関数・クロージャと直接計算です。順序依存のチェックサムを検算します。Naxus の累積値は private int に保持し、ホストへの返却時に一度だけ double に変換します。各言語で最適化・配布形式は異なります。特に 0 件ではループ全体が消える場合があります。
- `mise run perf-reactive-ab` は同じ開発用コンパイラで private double と private int を使った 64 件の購読例をコンパイルします。各 100 回予熱後に 1,000 回反復して検算し、実行順を入れ替えながら 16 組の中央値を比較します。命令数は ARM64 のアセンブリに含まれる静的な出現数です。
- `mise run perf-reactive` は動的な Provider 用 C 実装を直接呼び、emit、登録と解除、再入の拒否、8 件の登録から終了までを各 10 万回測ります。順序・件数・総和を検算し、別実行で残存確保を調べます。chain256 は Naxus で filter → map → take(64)、slow256 は容量 8 で 256 回発行後に残った 8 件を Task.yield を含む購読者に配信します。後者 2 件は各 1 万反復、単位は 256 件まとめて ns です。実 I/O の遅延は含みません。出力は out/perf/reactive 以下に保存します。

## M24 の HTTP と配信

`mise run perf-http-languages` は 127.0.0.1 の 19084 番を使い、結果を `out/perf/http/samples.csv` に保存します。`--clients 1 32 128 --ms 1000 --runs 3` が既定値です。`--only-naxus --naxus /path/to/app` で保存済みの実行ファイルを比較できます。使用する言語のバージョンは mise.toml を参照してください。

- `mise run perf-http-languages -- --only-naxus --workers 2 --clients 128 --out out/perf/http-w2` は一時コピーでワーカー数だけを変更します。1〜64 を指定できます。既存バイナリを使う `--naxus` とは併用できません。
- 負荷生成器は共通の Go プログラムです。HTTP/1.1 Keep-Alive、各接続の未完了要求は最大1件、パイプラインなし。接続直後の1往復と条件ごとの予熱を集計から外します。GET /api/health と 10 ms 待機する GET /api/wait を分けます。200、Content-Length、本文 `ok` を検査し、異常時は測定を失敗させます。エラー列は完走した測定だけが 0 になります。
- 表示は各試行の成功件数、件/秒、p50・p95・p99（µs）、サーバー CPU（1コアを100%）、RSS（MiB）の中央値です。CPU は ps の累積時間差と試行の実時間から計算します。RSS は約50 ms ごとの標本最大です。接続確立と集計の一部も CPU 測定区間に含まれます。同じマシンで負荷を生成するため、CPU 競合や負荷生成側の上限を含みます。
- Naxus は examples/web、C++ と Rust は固定リクエスト専用の TCP サーバーで接続ごとに1スレッド、Go は net/http、C# は Kestrel、TypeScript は Node.js の http を使います。HTTP 実装の機能範囲やヘッダー、タイマー精度が異なります。各言語の一般的な速度を示す値としては使えません。
- `mise run perf-web-workloads` は Naxus 専用です。Python asyncio のクライアントで SSE の受信間隔と WebSocket の echo を各32接続、隔離 DB の SELECT 1 と2回の INSERT の間に5 ms 待つトランザクションを各8接続で測ります。DB 接続は最大2本です。予熱後3回の中央値を表示します。時間の単位は ms、RSS は開始時と終了時の大きい方です。PostgreSQL 自体の使用量は含みません。

### 128・256接続での即時応答を6言語で比較する

```sh
mise run perf-http-languages -- --clients 128 256 --routes health --stagger \
  --ms 1000 --runs 3 --out out/perf/http-m24/steady
```

`--stagger` は初期接続を32本ずつ5 ms間隔で開始します。全接続の最初の1往復が成功してから同時に計測を開始します。接続済みの要求処理性能を調べる指定です。一斉接続も検査する場合はこのオプションを外します。言語ごとにサーバーを1つ起動し、接続数ごとに500 ms予熱した後、1秒の計測を3回行います。CPU 使用率の集計区間には接続準備と集計時間も含みます。

### HTTP の p99 を変更前後で比較する

同じサンプルの変更前と変更後のバイナリを別名で保存します。既定の4ワーカーと同じビルド条件を使い、計測中は他のビルドや負荷試験を止めます。

```sh
mise run perf-http-languages -- --baseline out/web/before --naxus out/web/after \
  --clients 128 32 1 --routes health --runs 6 --out out/perf/http-paired
```

`--baseline` の指定時は Naxus の2本だけを起動し、試行ごとに実行順を交互に入れ替えます。各プロセスで接続数ごとに予熱し、同じ組の測定には CSV の run 列で同じ番号を付けます。最終行に各試行の p99 の中央値（ms）と、変更後の p99 が短かった組数を表示します。CSV の時間は µs です。`--routes wait` で非同期待機のみを測定できます。指定しなければ health と wait の両方を測ります。

### HTTP の複数の性能目標を同時に確認する

```sh
mise run perf-http-languages -- --only-naxus --routes health --clients 128 \
  --runs 8 --target 1.2 200000 300 --out out/perf/http-target
```

`--target` には順に p99 の上限（ms）、毎秒の成功件数の下限、サーバー CPU 使用率の上限（%）を指定します。単一試行ですべての条件を満たし、エラーが0件だった回数を実装・経路・接続数別に表示します。各指標の中央値とは別に集計します。未達時にも CSV を残し、試行のばらつきを確認できます。上記に `--baseline out/web/before` を追加すると、交互測定の各実装について達成回数を比較できます。連続負荷の測定には `--ms 5000 --runs 3` を使います。

### PostgreSQL での比較

追加の Node.js パッケージはビルド出力用ディレクトリだけに導入します。DB の生成と破棄には `pg_config` が示す initdb、pg_ctl、psql を使用します。Prisma のクライアント生成は初回にエンジン取得を必要とする場合があります。

```sh
mkdir -p out/perf/orm
cp benchmarks/orm-src/package.json out/perf/orm/
mise exec node@26.15.0 -- npm install --prefix out/perf/orm --ignore-scripts --no-audit --no-fund
mise run perf-web-orm
```

`out/perf/orm/samples.csv` に保存します。3実装とも Unix ソケットだけで受け付ける一時クラスタに接続し、プール上限は2本、HTTP は1接続と8接続です。web-pg サンプルは1ワーカーを使用します。`GET /db/probe` で `SELECT 1 AS value` を実行し、値を確認してから `ok` を返します。Naxus は scalar、NestJS は Express と Prisma の $queryRaw（pg アダプタ）、または Drizzle の execute（node-postgres）を使用します。Naxus は単発文の後も DISCARD ALL を行います。各言語の HTTP 処理、DB ドライバ、行変換、セッション管理を含みます。複数行の読み出し、更新、トランザクションや ORM の機能全般はこの比較の対象外です。
