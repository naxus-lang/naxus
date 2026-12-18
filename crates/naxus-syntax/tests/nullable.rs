//! `field?: T` と `null` リテラル。

mod support;

use support::{TempNx, assert_check_ok};

#[test]
fn nullable_struct_literal_omit_and_null() {
    let fx = TempNx::new("nullable-struct");
    fx.write(
        "row.nx",
        r#"
struct Row {
  id: int;
  note?: string;
}
"#,
    );
    fx.write(
        "main.nx",
        r#"
import { Row } from './row.nx';
class App {
  run() {
    let a = new Row { id: 1 };
    let b = new Row { id: 2, note: null };
    if (a.note == null) {
      return 0.0;
    }
    if (b.note == null) {
      return 1.0;
    }
    return 2.0;
  }
}
"#,
    );
    assert_check_ok(&fx.main_path());
}

#[test]
fn nullable_int_field_compare_null() {
    let fx = TempNx::new("nullable-int");
    fx.write(
        "row.nx",
        r#"
struct Row {
  id: int;
  score?: int;
}
"#,
    );
    fx.write(
        "main.nx",
        r#"
import { Row } from './row.nx';
class App {
  run() {
    let r = new Row { id: 1, score: null };
    if (r.score == null) {
      return 0.0;
    }
    return 1.0;
  }
}
"#,
    );
    assert_check_ok(&fx.main_path());
}

#[test]
fn nullable_reassignment_in_statement_and_expression() {
    let fx = TempNx::new("nullable-reassignment");
    fx.write("row.nx", "struct Row { score?: int; }");
    for assignment in ["v = b.score;", "let x = v = b.score;"] {
        fx.write(
            "main.nx",
            &format!(
                r#"
import {{ Row }} from './row.nx';
class App {{
  run() {{
    let b = new Row {{ score: null }};
    let v = b.score;
    {assignment}
    return 0.0;
  }}
}}"#
            ),
        );
        support::assert_check_err(&fx.main_path(), &["nullable 変数への再代入には未対応です"]);
    }
}
