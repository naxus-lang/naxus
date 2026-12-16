//! コンパイル／読み込みエラーのメッセージ回帰テスト。

mod support;

use naxus_syntax::{load_program, parse_source_file, resolve};
use support::{TempNx, assert_check_err, assert_err_contains, assert_load_err};

#[test]
fn parse_error_reports_line() {
    let src = r#"
class App {
  run() {
    return +;
  }
}
"#;
    let (line, msg) = parse_source_file(src).expect_err("expected parse error");
    assert!(line >= 4, "line should point at bad token, got {line}");
    assert_err_contains(msg, &["式"]);
}

#[test]
fn load_missing_import_suggests_import_line() {
    let fx = TempNx::new("missing-import");
    fx.write(
        "sum-service.nx",
        "class SumService { compute() { return 0; } }\n",
    );
    fx.write(
        "main.nx",
        "class App { constructor(private sum: SumService) {} run() { return 0; } }\n",
    );

    assert_load_err(
        &fx.main_path(),
        &[
            "コンストラクタの型 SumService がプログラムにありません",
            "import { SumService }",
            "./sum-service.nx",
        ],
    );
}

#[test]
fn load_unresolved_import_path() {
    let fx = TempNx::new("bad-path");
    fx.write(
        "main.nx",
        r#"
import { SumService } from './no-such-file.nx';
class App { constructor(private sum: SumService) {} run() { return 0; } }
"#,
    );

    assert_load_err(
        &fx.main_path(),
        &["import を解決できません", "no-such-file.nx", ".nx"],
    );
}

#[test]
fn load_import_name_mismatch_kebab_pascal() {
    let fx = TempNx::new("import-name");
    fx.write(
        "sum-service.nx",
        "class SumService { compute() { return 0; } }\n",
    );
    fx.write(
        "main.nx",
        r#"
import { WrongName } from './sum-service.nx';
class App { constructor(private sum: WrongName) {} run() { return 0; } }
"#,
    );

    assert_load_err(&fx.main_path(), &["import { WrongName }", "SumService"]);
}

#[test]
fn load_class_name_must_match_kebab_file() {
    let fx = TempNx::new("class-name");
    fx.write(
        "sum-service.nx",
        "class NotSumService { compute() { return 0; } }\n",
    );
    fx.write(
        "main.nx",
        r#"
import { SumService } from './sum-service.nx';
class App { constructor(private s: SumService) {} run() { return 0; } }
"#,
    );

    assert_load_err(
        &fx.main_path(),
        &["sum-service.nx", "型名は SumService", "NotSumService"],
    );
}

#[test]
fn load_entry_must_be_main_nx() {
    let fx = TempNx::new("not-main");
    let path = fx.write("app.nx", "class App { run() { return 0; } }\n");
    let err = load_program(&path).expect_err("expected not main.nx");
    assert_err_contains(&err, &["エントリは main.nx"]);
}

#[test]
fn load_import_cycle_between_files() {
    let fx = TempNx::new("import-cycle");
    fx.write(
        "main.nx",
        r#"
import { Alpha } from './alpha.nx';
class App { constructor(private a: Alpha) {} run() { return 0; } }
"#,
    );
    fx.write(
        "alpha.nx",
        r#"
import { Beta } from './beta.nx';
class Alpha { constructor(private b: Beta) {} }
"#,
    );
    fx.write(
        "beta.nx",
        r#"
import { Alpha } from './alpha.nx';
class Beta { constructor(private a: Alpha) {} }
"#,
    );

    assert_load_err(&fx.main_path(), &["import に循環があります"]);
}

#[test]
fn di_ctor_cycle_reports_chain() {
    let fx = TempNx::new("di-cycle");
    fx.write(
        "main.nx",
        r#"
import { Foo } from './foo.nx';
class App { constructor(private f: Foo) {} run() { return 0; } }
"#,
    );
    // App は main 側で既にロード済みのため foo から import 不要
    fx.write("foo.nx", "class Foo { constructor(private a: App) {} }\n");

    let program = load_program(&fx.main_path()).expect("load should succeed");
    let err = resolve(&program).expect_err("expected DI cycle");
    assert_err_contains(&err, &["DI グラフに循環があります", "App", "Foo"]);
}

#[test]
fn check_undefined_variable() {
    let fx = TempNx::new("undef-var");
    fx.write(
        "main.nx",
        r#"
class App {
  run() {
    return mystery;
  }
}
"#,
    );
    assert_check_err(&fx.main_path(), &["未定義の変数", "mystery"]);
}

#[test]
fn check_console_foo_unsupported() {
    let fx = TempNx::new("console-foo");
    fx.write(
        "main.nx",
        r#"
class App {
  run() {
    console.foo(1);
    return 0;
  }
}
"#,
    );
    assert_check_err(&fx.main_path(), &["console.foo", "未対応"]);
}

#[test]
fn check_kv_foo_unsupported() {
    let fx = TempNx::new("kv-foo");
    fx.write(
        "main.nx",
        r#"
class App {
  run() {
    Kv.foo("a");
    return 0;
  }
}
"#,
    );
    assert_check_err(&fx.main_path(), &["Kv.foo", "未対応"]);
}

#[test]
fn check_pg_foo_unsupported() {
    let fx = TempNx::new("pg-foo");
    fx.write(
        "main.nx",
        r#"
class App {
  run() {
    PgConnection.foo();
    return 0;
  }
}
"#,
    );
    assert_check_err(&fx.main_path(), &["PgConnection.foo", "未対応"]);
}

#[test]
fn check_http_foo_unsupported() {
    let fx = TempNx::new("http-foo");
    fx.write(
        "main.nx",
        r#"
class App {
  run() {
    Http.post();
    return 0;
  }
}
"#,
    );
    assert_check_err(&fx.main_path(), &["Http.post", "未対応"]);
}

#[test]
fn parse_struct_method_rejected() {
    let src = r#"
struct Point {
  x: double;
  dist() { return 0; }
}
"#;
    let (_, msg) = parse_source_file(src).expect_err("expected parse error");
    assert_err_contains(msg, &["メソッド"]);
}

#[test]
fn load_ctor_struct_rejected() {
    let fx = TempNx::new("ctor-struct");
    fx.write(
        "point.nx",
        r#"
struct Point {
  x: double;
  y: double;
}
"#,
    );
    fx.write(
        "main.nx",
        r#"
import { Point } from './point.nx';
class App {
  constructor(private p: Point) {}
  run() { return 0; }
}
"#,
    );
    assert_load_err(&fx.main_path(), &["struct", "ctor"]);
}

#[test]
fn check_length_sq_wrong_arg_type() {
    let fx = TempNx::new("length-sq-arg");
    fx.write(
        "point.nx",
        r#"
struct Point {
  x: double;
  y: double;
}
"#,
    );
    fx.write(
        "geometry-service.nx",
        r#"
class GeometryService {
  lengthSq(p: Point) {
    return p.x;
  }
}
"#,
    );
    fx.write(
        "main.nx",
        r#"
import { Point } from './point.nx';
import { GeometryService } from './geometry-service.nx';
class App {
  constructor(private geo: GeometryService) {}
  run() {
    return this.geo.lengthSq(1);
  }
}
"#,
    );
    assert_check_err(&fx.main_path(), &["型が合いません", "p"]);
}

#[test]
fn check_wrong_method_arity() {
    let fx = TempNx::new("bad-arity");
    fx.write(
        "sum-service.nx",
        "class SumService { compute() { return 0; } }\n",
    );
    fx.write(
        "main.nx",
        r#"
import { SumService } from './sum-service.nx';
class App {
  constructor(private sum: SumService) {}
  run() {
    return this.sum.compute(1, 2);
  }
}
"#,
    );
    assert_check_err(
        &fx.main_path(),
        &["引数の個数が合いません", "SumService", "compute"],
    );
}

#[test]
fn arrays_check_shape_element_and_constant_bounds() {
    let fx = TempNx::new("arrays");
    for (stmt, msg) in [
        ("let b: Array<int, 1> = a;", "一致しません"),
        ("let b: Array<u8, 2> = a;", "一致しません"),
        ("let b = [1, false];", "同じ型"),
        ("let b = [];", "空配列"),
        ("let b = new Array<string, 2> {};", "固定幅"),
        ("let b = new Array<int, 4294967295> {};", "65536"),
        ("let b = new Array<int, 4294967296> {};", "u32"),
        ("let b = a[true];", "添字は int"),
        ("let b = a[-1];", "範囲外"),
        ("a[1+1] = 7;", "範囲外"),
        ("a[0] = u8(1);", "一致しません"),
        ("let b = a.slice(0, a.length()+1);", "範囲外"),
        ("let b = a.slice(2, 1);", "終了位置以下"),
        ("let b = a.slice(-1, 0);", "範囲外"),
        ("let b = a.slice(0, 1)[1];", "範囲外"),
        (
            "let b = a.slice(1, 2); let c = b; let d = c.slice(0, 2);",
            "範囲外",
        ),
        ("let b = a.slice(2, 2); let c = b[0];", "範囲外"),
        ("let b = new Array<int, 0> {}; let c = b[0];", "範囲外"),
    ] {
        let file = fx.write(
            "main.nx",
            &format!("class App {{run(){{let a=[1,2]; {stmt} return 0.0;}}}}"),
        );
        assert_check_err(&file, &[msg]);
    }
}

#[test]
fn slices_cannot_escape_or_mutate_their_source() {
    let fx = TempNx::new("slice-lifetime");
    for (method, msg) in [
        ("bad(a: Array<int, 1>): void { a[0] = 1; }", "読み取り専用"),
        ("bad(a: Slice<int>): void { a[0] = 1; }", "読み取り専用"),
        ("bad(a: Slice<int>): Slice<int> { return a; }", "返せません"),
        ("bad() { let a=[1]; return a.slice(0, 1); }", "返せません"),
        ("bad(): void { let s = [1].slice(0,1); }", "一時値"),
        (
            "bad(): void { let a=[1]; let s=a.slice(0,1); s=a.slice(0,0); }",
            "再代入",
        ),
        (
            "bad(): void { let a=[1]; let s=a.slice(0,1); if(true){ a[0]=0; } console.log(s.length()); }",
            "借用中",
        ),
        (
            "bad(): void { let a=[1]; let s=a.slice(0,1); for(let i=0;i<1;i=i+1){a[i]=2;} console.log(s.length()); }",
            "借用中",
        ),
        (
            "bad(): void { let a=[1]; let b=[2]; let s=true?a.slice(0,1):b.slice(0,1); b[0]=0; console.log(s.length()); }",
            "借用中",
        ),
        (
            "bad(): void { let a=[1]; let s=a.slice(0,1); let t=s.slice(0,0); a[0]=0; console.log(t.length()); }",
            "借用中",
        ),
        ("bad(): void { let s = new List<Slice<int>> {}; }", "Slice"),
    ] {
        let file = fx.write(
            "main.nx",
            &format!("class App {{ {method} run(){{return 0.0;}}}}"),
        );
        assert_check_err(&file, &[msg]);
    }
    fx.write("holder.nx", "struct Holder { s: Slice<int>; }");
    let file = fx.write(
        "main.nx",
        "import { Holder } from './holder.nx'; class App { run(){return 0.0;} }",
    );
    assert_load_err(&file, &["Slice", "フィールド"]);
}
