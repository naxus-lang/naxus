mod support;
use support::{TempNx, assert_check_err, assert_check_ok, assert_load_err};

fn project() -> TempNx {
    let tmp = TempNx::new("enum");
    tmp.write("mode.nx", "enum Mode { All; First; Last; }");
    tmp.write("row.nx", "struct Row { text: string; }");
    tmp.write(
        "choice.nx",
        "import { Row } from './row.nx'; enum Choice { Empty; Text(string); Data(Row); }",
    );
    tmp
}

const IMPORTS: &str = "import { Mode } from './mode.nx';
import { Choice } from './choice.nx';
import { Row } from './row.nx';";

#[test]
fn exhaustiveness_and_locations() {
    let tmp = project();
    for (arms, msg, position) in [
        (".First => {}", ".All, .Last", "main.nx:5:5"),
        (".All => {} .All => {}", "重複", "main.nx:6:17"),
        (".Other => {}", "未知", "main.nx:6:6"),
        (".Last(x) => {}", "値を持ちません", "main.nx:6:6"),
        ("", ".All, .First, .Last", "main.nx:5:5"),
    ] {
        tmp.write(
            "main.nx",
            &format!(
                "{IMPORTS}
class App {{run() {{
    match (Mode.First) {{
    {arms}
    }}
    return 0.0;
}}}}"
            ),
        );
        assert_check_err(&tmp.main_path(), &[msg, position]);
    }
}

#[test]
fn constructors_are_nominal_and_payloads_are_checked() {
    let tmp = project();
    for (stmt, reason) in [
        ("let m=Mode.Firts;", "Firts"),
        ("let m=Mode.First();", "括弧"),
        ("let m=Choice.Text;", "1 個"),
        ("let m=Choice.Text(3);", "string"),
        ("let m=Choice.Text(1,2);", "1 個"),
        ("let m=new Choice { x: 1 };", "new"),
        ("let m: Mode;", "初期値"),
        ("let m=Mode.First==1;", "同じ型"),
        ("let m=Mode.First==Choice.Empty;", "同じ型"),
        ("let m=Mode.Last<Mode.First;", "同じ型"),
        ("let m=Choice.Empty==Choice.Empty;", "演算子"),
        ("match(1) {}", "enum"),
        ("if(Mode.First) {}", "条件式"),
        ("for(;Choice.Empty;) {}", "条件式"),
        ("match(Choice.Empty) { .Text => {} }", "束縛"),
        (
            "match(Choice.Empty) { .Text(t) => {} .Data(_) => {} .Empty => {} } console.log(t);",
            "t",
        ),
        ("let m=new List<Mode> {};", "要素型"),
        ("let m=new Map<string,Choice> {};", "値型"),
        ("let m=Json.decode<Choice>('{}');", "enum"),
        ("let m=Json.encode(Choice.Empty);", "Json.encode"),
    ] {
        tmp.write(
            "main.nx",
            &format!("{IMPORTS} class App {{run(){{ {stmt} return 0.0; }}}}"),
        );
        assert_check_err(&tmp.main_path(), &[reason]);
    }
}

#[test]
fn enum_names_do_not_override_local_bindings_or_existing_method_names() {
    let tmp = project();
    tmp.write(
        "main.nx",
        &format!(
            r#"{IMPORTS} class App {{
        match(enum:int):int{{return enum;}}
        read(Mode:Row):string{{return Mode.text;}}
        run(){{ let enum=this.match(2);let match=Mode.First;
            match(match){{.First=>{{console.log(enum);}} .Last=>{{}} .All=>{{}}}}
            return 0.0;
        }}
    }}"#
        ),
    );
    assert_check_ok(&tmp.main_path());
}

#[test]
fn merge_only_continuing_arms_and_forbid_moving_the_subject() {
    let tmp = project();
    for (body, msg) in [
        ("let moved=x;", Some("借用中")),
        ("let moved=row;", Some("移動済み")),
        ("let moved=row; return 1.0;", None),
    ] {
        tmp.write(
            "main.nx",
            &format!(
                r#"{IMPORTS} class App {{run(){{
            let row = new Row {{text:"ok"}};
            let x=Choice.Empty;
            match(x){{.Empty=>{{{body}}} .Text(_)=>{{}} .Data(_)=>{{}}}}
            console.log(row.text);
            return 0.0;
        }}}}"#
            ),
        );
        if let Some(reason) = msg {
            assert_check_err(&tmp.main_path(), &[reason]);
        } else {
            assert_check_ok(&tmp.main_path());
        }
    }
}

#[test]
fn borrowed_payload_cannot_escape() {
    let tmp = project();
    for body in [
        "return r;",
        r#"let y=Choice.Data(true ? r : r); return new Row {text:"no"};"#,
        "let y=r;return y;",
        "let y=Choice.Data(r);return new Row {text:\"no\"};",
    ] {
        tmp.write(
            "main.nx",
            &format!(
                r#"{IMPORTS} class App {{
           f(c:Choice):Row{{
             match(c){{ .Empty=>{{return new Row {{text:""}};}}
               .Text(s)=>{{return new Row {{text:s}};}} .Data(r)=>{{{body}}} }}
           }}
           run(){{return 0.0;}}
        }}"#
            ),
        );
        assert_check_err(&tmp.main_path(), &["借用"]);
    }
}

#[test]
fn return_type_and_fallthrough_are_checked_across_arms() {
    let tmp = project();
    tmp.write(
        "main.nx",
        &format!(
            "{IMPORTS} class App {{
        f(m:Mode):void {{match(m){{.All=>{{return 1;}} .First=>{{}} .Last=>{{}}}}}}
        run(){{return 0.0;}}
    }}"
        ),
    );
    assert_check_err(&tmp.main_path(), &["void"]);
    for (body, reason) in [("return true;", "一致しません"), ("", "全ての経路")] {
        tmp.write("main.nx",&format!("{IMPORTS} class App {{
            f(m:Mode):int {{ match(m){{.All=>{{return 1;}} .First=>{{return 2;}} .Last=>{{{body}}}}} }}
            run(){{return 0.0;}}
        }}"));
        assert_check_err(&tmp.main_path(), &[reason]);
    }
}

#[test]
fn declarations_have_unique_variants_and_finite_owned_layouts() {
    let tmp = project();
    tmp.write(
        "main.nx",
        "import { Mode } from './mode.nx'; class App {run(){return 0.0;}}",
    );
    for (body, reason) in [
        ("", "選択肢"),
        ("All; All;", "重複"),
        ("Data(Slice<u8>);", "基本型"),
        ("Data(Mode);", "基本型"),
        ("Data(native);", "具体型"),
    ] {
        tmp.write("mode.nx", &format!("enum Mode {{ {body} }}"));
        assert_load_err(&tmp.main_path(), &[reason]);
    }
    tmp.write("box.nx", "struct Box<T> { value: T; }");
    tmp.write(
        "mode.nx",
        "import { Box } from './box.nx'; enum Mode { Child(Box<Mode>); }",
    );
    assert_load_err(&tmp.main_path(), &["循環"]);
}
