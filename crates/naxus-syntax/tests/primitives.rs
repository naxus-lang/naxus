//! `int` / `boolean` プリミティブの型・コード生成スモーク。

mod support;

use support::{TempNx, assert_check_err, assert_check_ok};

#[test]
fn int_arithmetic_and_boolean_condition() {
    let fx = TempNx::new("int-bool");
    fx.write(
        "main.nx",
        r#"
class App {
  run() {
    let n = 40 + 2;
    return n;
  }
}
"#,
    );
    assert_check_err(&fx.main_path(), &["App.run()", "double", "string"]);
}

#[test]
fn int_bool_in_method_and_struct() {
    let fx = TempNx::new("int-struct");
    fx.write(
        "flags.nx",
        r#"
struct Flags {
  count: int;
  enabled: boolean;
}
"#,
    );
    fx.write(
        "counter.nx",
        r#"
import { Flags } from './flags.nx';
class Counter {
  bump(f: Flags) {
    if (f.enabled) {
      return f.count + 1;
    }
    return f.count;
  }
}
"#,
    );
    fx.write(
        "main.nx",
        r#"
import { Flags } from './flags.nx';
import { Counter } from './counter.nx';
class App {
  constructor(private counter: Counter) {}
  run() {
    let f = new Flags { count: 41, enabled: true };
    let next = this.counter.bump(f);
    return next;
  }
}
"#,
    );
    assert_check_err(&fx.main_path(), &["App.run()", "double", "string"]);
}

#[test]
fn run_returns_double_with_boolean_branch() {
    let fx = TempNx::new("bool-branch");
    fx.write(
        "main.nx",
        r#"
class App {
  run() {
    let ok = false;
    if (ok) {
      return 1.0;
    }
    return 42.0;
  }
}
"#,
    );
    assert_check_ok(&fx.main_path());
}

#[test]
fn int_equality_drives_double_return() {
    let fx = TempNx::new("int-eq");
    fx.write(
        "main.nx",
        r#"
class App {
  run() {
    let x = 1 + 1;
    let same = x == 2;
    if (same) {
      return 2.0;
    }
    return 0.0;
  }
}
"#,
    );
    assert_check_ok(&fx.main_path());
}
