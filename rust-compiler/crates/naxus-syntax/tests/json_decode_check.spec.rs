//! `Json.decode` + struct の List / Map フィールド（意味解析スモーク）。

mod support;

use support::TempNx;

fn compiler_examples(path: &str) -> std::path::PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../..")
        .join(path)
}

use std::path::PathBuf;

#[test]
fn check_http_create_user_json_decode() {
    let src = compiler_examples("examples/http/main.nx");
    if !src.is_file() {
        return;
    }
    support::assert_check_ok(&src);
}

#[test]
fn check_json_decode_collections_fixture() {
    let dir = TempNx::new("json-decode-collections");
    let main = dir.write(
        "main.nx",
        r#"import { Payload } from './payload.nx';

class App {
  run() {
    let body = "";
    let p = Json.decode<Payload>(body);
    if (p.id == 1) {
      return 0.0;
    }
    return 1.0;
  }
}
"#,
    );
    dir.write(
        "payload.nx",
        r#"struct Payload {
  id: int;
  tags?: List<string>;
  meta?: Map<string, string>;
}"#,
    );
    support::assert_check_ok(&main);
}

#[test]
fn check_json_decode_list_of_struct() {
    let src = compiler_examples("examples/json-list/main.nx");
    support::assert_check_ok(&src);
}
