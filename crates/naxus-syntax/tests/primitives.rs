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

#[test]
fn explicit_widths_overload_and_alias() {
    let fx = TempNx::new("numeric-overloads");
    fx.write(
        "main.nx",
        r#"
class App {
  select(n: i32): u32 { return u32(n); }
  select(n: u32): i32 { return i32(n); }
  run() {
    let n: u32 = this.select(i32(-1));
    let m: i32 = this.select(n);
    let value: i64 = int(m);
    let i: int = value;
    return double(i);
  }
}"#,
    );
    assert_check_ok(&fx.main_path());
}

#[test]
fn numeric_boundaries_are_checked_before_codegen() {
    let fx = TempNx::new("numeric-bounds");
    for (expr, reason) in [
        ("1 << -1", "シフト幅"),
        ("u8(1) >> 8", "シフト幅"),
        ("u32(1) << 32", "シフト幅"),
        ("u64(1) >> 64", "シフト幅"),
        ("i32(2) + u32(1)", "同型"),
        ("f32(1) % f32(1)", "演算子"),
    ] {
        fx.write(
            "main.nx",
            &format!("class App {{ run() {{ let x = {expr}; return 0.0; }} }}"),
        );
        assert_check_err(&fx.main_path(), &[reason]);
    }
}

#[test]
fn json_rejects_unsupported_nested_numeric_fields() {
    let fx = TempNx::new("numeric-json");
    fx.write("record.nx", "struct Record { bytes: List<u8>; }");
    fx.write(
        "main.nx",
        r#"import { Record } from './record.nx';
class App { run() { let r = Json.decode<Record>("{}"); return 0.0; } }"#,
    );
    assert_check_err(&fx.main_path(), &["Json.decode", "Record.bytes", "u8"]);
}

#[test]
fn decimal_literals_and_overloads_keep_their_type() {
    let fx = TempNx::new("decimal-overloads");
    fx.write(
        "main.nx",
        r#"
class App {
  value(x: decimal): decimal { return x; }
  value(x: double): double { return x; }
  run() {
    let a: decimal = this.value(123456789012345678901234567890123456789m);
    let b: decimal = a.divide(3m, 2, RoundingMode.HalfEven);
    let c: double = this.value(1.0);
    return c;
  }
}"#,
    );
    assert_check_ok(&fx.main_path());
}

#[test]
fn decimal_requires_explicit_precision_choices() {
    let fx = TempNx::new("decimal-diagnostics");
    for (expr, reason) in [
        ("1m + 1", "同型"),
        ("1m * 1.0", "同型"),
        ("decimal(f32(1))", "十進文字列"),
        ("1m.round(-1, RoundingMode.Up)", "桁数"),
        ("1m.divide(3m, 2, 1)", "丸め方法"),
        ("1m.round(2)", "丸め方法"),
    ] {
        fx.write(
            "main.nx",
            &format!("class App {{ run() {{ let x = {expr}; return 0.0; }} }}"),
        );
        assert_check_err(&fx.main_path(), &[reason]);
    }
}
