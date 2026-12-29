# 同期ファイル I/O

`Files` は状態を持たない DI 用サービスです。相対パスの基準は生成したプログラムの実行時の作業ディレクトリです。

```nx
import { Files } from '@naxus/io/files';
import { TextEncoding } from '@naxus/io/text-encoding';

class App {
  constructor(private files: Files) {}

  run() {
    let text = this.files.readText("report.txt", TextEncoding.Cp932);
    this.files.writeText("report.utf8.txt", text);
    return 0.0;
  }
}
```

## API

| 呼び出し | 結果 |
|---|---|
| `readText(path)` | 改行と埋め込み NUL を保持した所有文字列 |
| `writeText(path, text)` | 排他的に新規作成。既存なら `AlreadyExists` |
| `replaceText(path, text)` | 同じディレクトリに一時ファイルを作り、書き込みと close が成功したら rename |
| `openText(path)` | `TextReader` の `readLine()` は `LineRead.Line(text)` または `LineRead.Eof`。`readAll()` は現在位置から末尾まで |
| `openRead(path)` | `FileReader.read()` は `ChunkRead.Data(chunk)` または `ChunkRead.Eof`。`chunk.data` は 4 KiB、有効範囲は `chunk.data.slice(0, chunk.size)` |
| `openWrite(path)` | 新しいファイルに `FileWriter.write(bytes: Slice<u8>)` でバイト列、`writeLine(text)` で UTF-8 と LF を書く |
| `createDirectory(path)` | 親が存在する場合に 1 階層作成 |
| `list(path)` | 直下の `List<DirectoryEntry>` を名前の UTF-8 バイト順で返す。`name`、`isFile`、`isDirectory`、`isSymlink` を持ち、リンク先は調べない |

`readText`、`writeText`、`replaceText`、`openText` の末尾に `TextEncoding.Utf8`（既定）、`Utf16Le`、`Utf16Be`、`Cp932` を指定できます。入力先頭の一致する BOM は 1 個取り除きます。出力に BOM は追加しません。不正な入力、変換不能な文字、矛盾する UTF-16 BOM は `IoErrorKind.Encoding` です。`readLine()` は LF と CRLF を除去し、空行と EOF を区別します。行単位のメモリ使用量は最長行の長さに依存します。

`IoError` は `operation`、`path`、`kind`、`osCode` を持ちます。OS コードがない場合は 0 です。パス中の NUL は拒否します。[Interceptor](../../../scripts/io/errors.nx) で種類ごとに処理できます。`readText` のオープンに失敗した場合、`operation` は `"openText"` です。

ストリームは各自の位置を持ち、所有者の破棄時に自動で閉じます。書き込み完了を確認するには `close()` を明示してください。二度目の close は何もせず、閉じた後の読み書きはエラーです。新規作成では失敗時に途中までの内容が残ることがあります。`replaceText` は既存のファイル属性を継承しません。電源断時の永続性や DB との同時コミットは保証しません。

## メモリ上の変換

`@naxus/io/text-conversion` の [TextConversion](text-conversion.nx) を注入すると、ファイルを開かずに変換できます。`decode(bytes, encoding)` は完全な `Slice<u8>` を受け取り、所有文字列を返します。`encode(text, encoding)` が返す [EncodedText](encoded-text.nx) は `read()` で `ChunkRead.Eof` まで読み取ります。BOM と不正な文字の扱いはファイルと同じです。変換時の `IoError` はパスが空で、操作名は `decode` または `encode` です。

## 実行

コンパイラリポジトリのルートから `mise run aot-io` で検証できます。macOS で [compiler-mini](../../../examples/compiler-mini/file/main.nx) を手動で動かす場合は次の手順を使います。

```sh
mise run build
target/debug/naxus compile examples/compiler-mini/file/main.nx -o out/file-mini.ll
xcrun clang -O2 -Wno-override-module out/file-mini.ll runtime/naxus_rt.c runtime/naxus_io.c runtime/naxus_map.c runtime/naxus_list.c runtime/naxus_json.c -o out/file-mini
(cd examples/compiler-mini/file && ../../../out/file-mini)
```

開発 SDK の Native ビルドでは、開閉・コピーにはバイナリ I/O、既定・明示の UTF-8 にはテキスト処理を選びます。追加の変換は文字コードごとに選びます。現在の macOS SDK で libiconv が必要になるのは、UTF-16LE・UTF-16BE・CP932 の実装を選んだ場合か、他の機能が要求した場合です。

## ファイル種別と SHA-256

macOS arm64 の Native アプリでは、[FileInfo](file-info.nx) と [Sha256](sha256.nx) をそれぞれ `@naxus/io/file-info` と `@naxus/io/sha256` から読み込み、コンストラクタで受け取ります。

- `isFile(path)` は通常ファイル、`isDirectory(path)` はディレクトリのときに真を返します。末尾のシンボリックリンクや存在しないパスではどちらも偽です。
- `file(path)` は通常ファイルの全バイト、`text(value)` は文字列の UTF-8 バイト列から SHA-256 を計算し、小文字の16進64桁で返します。末尾のリンク、読めないファイルなど、取得に失敗すると空文字列を返します。空ファイルでは空のバイト列の SHA-256 が得られます。

## 可変長のバイトストリーム

[コピーの例](../../../examples/io/main.nx) の `packet.bin` には、通常ファイルのほか POSIX の名前付きパイプを指定できます。`read()` は同期式で、1 回の読み取りで得た 1〜4,096 バイトを返します。短い読み取りでも `.Eof` が返るまで続けます。パイプは書き手の接続やデータの到着を待つ場合があります。通常ファイルでは末尾で `.Eof` になり、追記を待ちません。`openWrite` は新規ファイル作成用です。

[PCM の例](../../../examples/io/pcm/main.nx) は `audio.pcm` の符号付き 16 ビット、リトルエンディアン、モノラルの生データからサンプル数とピーク絶対値を計算します。読み取ったバイト数が奇数なら最後の 1 バイトを次に持ち越し、終端でも余れば `TruncatedSample` を送出します。音声デバイスの初期化や WAV ヘッダーの解析は行いません。

[ファイルが見つからない場合の例](../../../examples/io/fallback/file-service.nx) では `@UseInterceptor(FileFallback)` を読み込みメソッドに付け、`IoErrorKind.NotFound` だけを既定ファイルの内容に変換します。

## 外部資源

[io-ffi.nx](io-ffi.nx) のように `*-ffi.nx` で `@NativeResource("解放関数名") extern type IoFile;` を宣言します。名前は型の識別にだけ使います。実行時の `NativeHandle<IoFile>` はポインタ 1 個です。管理領域にはパスや開閉状態などを含められます。

- 取得用 extern は新しい所有権を返し、[FileReader](file-reader.nx) などの private フィールドを直接初期化します。ハンドル単体は変数・戻り値・コンテナに保存できません。
- object の移動で所有権も移ります。通常の extern は同じ種類のハンドルを呼び出し中だけ借ります。C 側で保持・解放しないでください。ハンドルを受け取る extern の文字列結果は借用ビューとし、呼び出し直後にコンパイラが複製します。
- 同じ FFI ファイルの `(NativeHandle<IoFile>): void` 解放関数をコンパイラが呼びます。初期化途中での失敗も含め、取得済みのフィールドを宣言の逆順に破棄します。解放関数は未クローズ時の処理と管理領域の解放を行います。
- `Array<u8, N>` を返す extern の C 関数は先頭にゼロ初期化された出力先と容量（`int64_t`）を受け取って `void` を返します。`Slice<u8>` 引数は読み取り専用アドレスと長さ（`int64_t`）に展開されます。どちらも呼び出し中だけ有効です。

PostgreSQL の共有接続は引き続き [Pg](../db/README.md) と `@Lifecycle()` で管理します。
