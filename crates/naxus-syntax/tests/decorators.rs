//! デコレータ基盤の統合テスト。

mod support;

use naxus_syntax::diagnostic::DiagnosticSeverity;
use naxus_syntax::{check, load_program, registered_handler_names, resolve};
use support::{TempNx, assert_err_contains};

#[test]
fn resolve_warns_on_unregistered_decorator_handler() {
    let tmp = TempNx::new("decorator-warn");
    tmp.write(
        "marker.nx",
        r#"@decorator()
class Marker {
  constructor(label: string) {
  }
}"#,
    );
    tmp.write(
        "svc.nx",
        r#"class Svc {
  ping() {
    return 0.0;
  }
}"#,
    );
    tmp.write(
        "main.nx",
        r#"import { Marker } from './marker.nx';
import { Svc } from './svc.nx';

class App {
  constructor(private svc: Svc) {}

  @Marker("ping")
  run() {
    return 0.0;
  }
}"#,
    );

    assert!(
        !registered_handler_names().contains("Marker"),
        "test assumes Marker has no handler"
    );

    let program = load_program(&tmp.main_path()).expect("load");
    let mut di = resolve(&program).expect("resolve");
    assert!(
        di.warnings.iter().any(|w| {
            w.severity == DiagnosticSeverity::Warning
                && w.message.contains("Marker")
                && w.message.contains("未登録")
        }),
        "expected unregistered handler warning, got: {:?}",
        di.warnings
    );
    check(&mut di).expect("check should pass");
}

#[test]
fn meta_decorator_requires_empty_parens() {
    let tmp = TempNx::new("meta-paren");
    tmp.write(
        "bad.nx",
        r#"@decorator
class Bad {
  constructor() {
  }
}"#,
    );
    tmp.write(
        "main.nx",
        r#"import { Bad } from './bad.nx';

class App {
  run() {
    return 0.0;
  }
}"#,
    );
    let program = load_program(&tmp.main_path()).expect("load");
    let err = resolve(&program).expect_err("meta without parens");
    assert_err_contains(&err, &["@decorator()", "()` 必須"]);
}
