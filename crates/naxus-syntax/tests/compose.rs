mod support;

use naxus_syntax::{ast::Expr, check, di::ResolvedDi, load_program, resolve};
use support::TempNx;

fn project(decorator: &str, app: &str) -> Result<ResolvedDi, String> {
    let tmp = TempNx::new("compose");
    tmp.write("rule.nx", decorator);
    tmp.write(
        "tag.nx",
        "@decorator() class Tag { constructor(text: string) {} }",
    );
    tmp.write(
        "sink.nx",
        r#"class Sink {
        start(s: string): void { console.log(s); }
        stop(): void {}
        outer(): void {}
        inner(): void {}
        pair(n: int, ok: boolean): void {}
    }"#,
    );
    tmp.write(
        "main.nx",
        &format!(
            r#"
        import {{ Rule }} from './rule.nx';
        import {{ Sink }} from './sink.nx';
        import {{ Tag }} from './tag.nx';
        {app}"#
        ),
    );
    let mut di = resolve(&load_program(&tmp.main_path())?)?;
    check(&mut di).map_err(|e| e.to_string())?;
    Ok(di)
}

fn calls(exprs: &[Expr]) -> Vec<&str> {
    exprs
        .iter()
        .map(|expr| {
            let Expr::MethodCall {
                receiver, method, ..
            } = expr
            else {
                panic!()
            };
            assert!(matches!(receiver.as_ref(), Expr::Field { field, .. } if field == "audit"));
            method.as_str()
        })
        .collect()
}

#[test]
fn class_and_method_metadata_are_local_and_compile_time_only() {
    let di = project(
        r#"
        @decorator() class Rule {
          constructor(sink: ClassRef) {}
          compose(m: MethodRef) {
            let c: ClassRef = m.owner;
            let tags = m.getDecorators();
            if (tags.has(Tag)) {
              let enter: MethodRef = this.sink.getMethod("start");
              m.before(enter, c.getDecorators().get(Tag).text);
              if (tags[0].getType() == Tag) {
                m.before(enter, tags[0].text);
              }
              m.before(this.sink.pair, tags.length, c == App);
              m.after(this.sink.stop);
            } else {
              m.before(this.sink.start, m.name);
            }
          }
        }"#,
        r#"
        @Rule(Sink) @Tag("outer") class App {
          constructor(private audit: Sink) {}
          @Tag("inner") run() { return 1.0; }
          other(): void {}
        }"#,
    )
    .unwrap();
    let plans = &di.decorator_artifacts.compositions;
    let run = &plans[&("App".into(), "run".into())];
    assert_eq!(calls(&run.before), ["start", "start", "pair"]);
    assert_eq!(calls(&run.after), ["stop"]);
    let other = &plans[&("App".into(), "other".into())];
    assert!(other.after.is_empty());
    for (call, expected) in [
        (&run.before[0], "outer"),
        (&run.before[1], "inner"),
        (&other.before[0], "other"),
    ] {
        assert!(
            matches!(call, Expr::MethodCall { args,.. } if matches!(&args[..], [Expr::String(s)] if s == expected))
        );
    }
    assert!(
        matches!(&run.before[2], Expr::MethodCall { args,.. } if matches!(&args[..], [Expr::Int(1), Expr::Bool(true)]))
    );
    assert!(di.warnings.is_empty());
    assert_eq!(di.providers.len(), 2);
}

#[test]
fn method_refs_preserve_layer_order_and_statement_order() {
    let di = project(
        r#"
      @decorator() class Rule {
        constructor(hook: MethodRef) {}
        compose(target: MethodRef) {
          target.before(this.hook);
          target.after(this.hook);
          target.after(Sink.stop);
        }
      }"#,
        r#"
      @Rule(Sink.outer) class App {
        constructor(private audit: Sink) {}
        @Rule(Sink.inner) run() { return 0.0; }
      }"#,
    )
    .unwrap();
    let calls_for_run = &di.decorator_artifacts.compositions[&("App".into(), "run".into())];
    assert_eq!(calls(&calls_for_run.before), ["outer", "inner"]);
    assert_eq!(
        calls(&calls_for_run.after),
        ["inner", "stop", "outer", "stop"]
    );
}

#[test]
fn metadata_and_refs_are_checked_before_codegen() {
    for (body, reason) in [
        ("m.before(Sink.noSuch);", "noSuch"),
        ("m.after(Sink);", "MethodRef"),
        ("m.after(Sink.start);", "引数は 1 個"),
        ("m.before(Sink.start, 42);", "string"),
        ("m.before(Sink.start, m);", "実行時"),
        ("let ref: ClassRef = Sink.stop;", "MethodRef"),
        (
            "let tags = m.getDecorators(); let t = tags.get(Tag);",
            "適用されていません",
        ),
        ("let t = m.getDecorators()[4];", "範囲外"),
        (
            "let t = Tag.getDecorators()[0].getType();",
            "メタデコレータ",
        ),
        ("let x = m.getDecorators().has(Sink);", "デコレータ定義"),
        ("Sink.stop.before(Sink.outer);", "適用先以外"),
        ("console.log(1);", "compose"),
        ("let x = Sink.stop();", "呼び出せません"),
    ] {
        let err = project(
            &format!("@decorator() class Rule {{ compose(m: MethodRef) {{ {body} }} }}"),
            "class App { constructor(private audit: Sink) {} @Rule() run() { return 0.0; } }",
        )
        .unwrap_err();
        assert!(
            err.contains(reason) && err.contains("App.run"),
            "{body} -> {err}"
        );
    }
}

#[test]
fn invalid_declarations_and_ambiguous_receivers_are_rejected() {
    let rule = "@decorator() class Rule { constructor(h: MethodRef) {} compose(m: MethodRef) { m.before(this.h); } }";
    for (params, arg, reason) in [
        ("", "Sink.stop", "直接注入"),
        ("private a: Sink, private b: Sink", "Sink.stop", "直接注入"),
        ("private s: Sink", "Sink.none", "none"),
        ("private s: Sink", "Sink", "MethodRef"),
        ("private s: Sink", "Missing.stop", "MethodRef"),
    ] {
        let err = project(
            rule,
            &format!(
                "class App {{ constructor({params}) {{}} @Rule({arg}) run() {{ return 0.0; }} }}"
            ),
        )
        .unwrap_err();
        assert!(err.contains(reason), "{err}");
    }
    let err = project(
        "@decorator() class Rule { compose(t: ClassRef) {} }",
        "class App { @Rule() run() { return 0.0; } }",
    )
    .unwrap_err();
    assert!(err.contains("MethodRef"), "{err}");
}
