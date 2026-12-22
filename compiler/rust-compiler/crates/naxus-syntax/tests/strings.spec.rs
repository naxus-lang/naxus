mod support;
use support::{TempNx, assert_check_err, assert_check_ok};

#[test]
fn utf8_method_signatures_and_call_locations() {
    let tmp = TempNx::new("utf8-signatures");
    for (op, reason) in [
        ("codePointAt(1.0)", "int"),
        ("byteOffset(true)", "int"),
        ("scalarIndex()", "1 個"),
        ("substring(0)", "2 個"),
        ("substring(0, false)", "第 2 引数"),
        ("contains(1)", "string"),
        ("indexOf<int>(1)", "型引数"),
        ("startsWith(1)", "string"),
        ("endsWith()", "1 個"),
    ] {
        let main = tmp.write(
            "main.nx",
            &format!("class App {{ run() {{\n  \"日𐐀\".{op};\n  return 0.0;\n}} }}"),
        );
        assert_check_err(&main, &[reason, "main.nx:2:8"]);
    }
}

#[test]
fn substring_checks_scalar_limits_and_constant_arithmetic() {
    let tmp = TempNx::new("utf8-ranges");
    for (args, reason) in [
        ("0, 4", "範囲外"),
        ("1, 2 + 2", "範囲外"),
        ("0 - 1, 0", "範囲外"),
        ("2, 1", "開始位置"),
        ("0, \"A日𐐀\".length() + 1", "範囲外"),
    ] {
        let main = tmp.write(
            "main.nx",
            &format!("class App {{ run() {{ \"A日𐐀\".substring({args}); return 0.0; }} }}"),
        );
        assert_check_err(&main, &["substring", reason]);
    }
    let main = tmp.write(
        "main.nx",
        r#"class App {
        run(){ let i=4; i=3; "A日𐐀".substring(i,3); "A日𐐀".substring(3,3); return 0.0; }
    }"#,
    );
    assert_check_ok(&main);
}

#[test]
fn string_methods_are_selected_by_receiver_type() {
    let tmp = TempNx::new("utf8-methods");
    tmp.write(
        "service.nx",
        "class Service { contains(count:int):int { return count; } }",
    );
    let main = tmp.write(
        "main.nx",
        r#"import { Service } from './service.nx';
    class App {
        constructor(private service: Service) {}
        substring(): int { return 1; }
        check<T>(s:T):boolean { return s.substring(0, 1).contains("a"); }
        run() {
            let n:int=this.service.contains(this.substring());
            let ok:boolean=this.check("ab");
            let i:int="ab".indexOf("b");
            return 0.0;
        }
    }"#,
    );
    assert_check_ok(&main);
}
