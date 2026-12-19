use super::{DiStorage, emit_module};
use naxus_syntax::ast::{FileDecl, TopLevel};
use naxus_syntax::{load_program, parse_source_file};
use std::path::Path;

fn body<'a>(ir: &'a str, signature: &str) -> &'a str {
    ir.split_once(signature)
        .unwrap()
        .1
        .split_once("\n}")
        .unwrap()
        .0
}

#[test]
fn recovery_is_local_to_the_decorated_call() {
    let p =
        load_program(&Path::new(env!("CARGO_MANIFEST_DIR")).join("examples/io/fallback/main.nx"))
            .unwrap();
    for storage in [DiStorage::Arena, DiStorage::Stack] {
        let ir = emit_module(&p, storage).unwrap();
        let call = body(&ir, "define ptr @FileService_read(");
        assert_eq!(call.matches("@FileService_read.body(").count(), 1);
        assert_eq!(call.matches("@FileFallback_error(").count(), 1);
        let run = body(&ir, "define double @App_run(");
        assert_eq!(run.matches("@FileService_read(").count(), 1);
        assert!(!run.contains("@FileFallback_error("));
    }
}

#[test]
fn direct_calls_wrap_every_return_and_preserve_the_result() {
    let p = load_program(&Path::new(env!("CARGO_MANIFEST_DIR")).join("examples/compose/main.nx"))
        .unwrap();
    for storage in [DiStorage::Arena, DiStorage::Stack] {
        let ir = emit_module(&p, storage).unwrap();
        for symbol in [
            "UseInterceptor",
            "Around",
            "Label",
            "getDecorators",
            "MethodRef",
        ] {
            assert!(!ir.contains(symbol), "{symbol}");
        }
        let find = body(&ir, "define ptr @App_findAll(");
        assert_eq!(find.matches("@Logger_before(").count(), 1);
        assert_eq!(find.matches("@Logger_after(").count(), 2);
        assert!(
            find.find("@Logger_before(").unwrap()
                < find.find("@naxus_console_log_string(").unwrap()
        );
        assert_eq!(find.matches("ret ptr").count(), 2);
        for exit in find.split("ret ptr").take(2) {
            assert_eq!(exit.matches("@Logger_after(").count(), 1);
            assert!(exit.contains("@naxus_string_dup("));
        }
        let run = body(&ir, "define ptr @App_run(");
        assert!(run.find("@Logger_open(").unwrap() < run.find("@App_findAll(").unwrap());
        assert!(run.rfind("@App_findAll(").unwrap() < run.find("@Logger_close(").unwrap());
        assert_eq!(run.matches("@App_findAll(").count(), 2);
    }
}

#[test]
fn a_user_defined_class_rule_can_select_standard_http_routes() {
    let mut p =
        load_program(&Path::new(env!("CARGO_MANIFEST_DIR")).join("examples/http/main.nx")).unwrap();
    p.items
        .retain(|item| !matches!(item, TopLevel::Class(c) if c.name == "HealthController"));
    for src in [
        r#"@decorator() class Audit {
            compose(m: MethodRef) {
                let tags = m.getDecorators();
                if (tags.has(Get)) {
                    m.before(Recorder.record, tags.get(Get).path);
                    m.after(Recorder.finish);
                }
            }
        }"#,
        r#"class Recorder {
            record(path: string): void { console.log(path); }
            finish(): void {}
        }"#,
        r#"@Audit() class HealthController {
            constructor(private recorder: Recorder) {}
            @Get("/health")
            checkHealth() { this.helper(); return new HttpResponse { status: 200.0, body: "ok", contentType: "" }; }
            helper(): void {}
            unused(): void {}
        }"#,
    ] {
        let FileDecl::Class(c) = parse_source_file(src).unwrap().decl else {
            panic!()
        };
        p.items.push(TopLevel::Class(c));
    }
    let ir = emit_module(&p, DiStorage::Arena).unwrap();
    let check = body(&ir, "define ptr @HealthController_checkHealth(");
    assert_eq!(check.matches("@Recorder_record(").count(), 1);
    assert_eq!(check.matches("@Recorder_finish(").count(), 1);
    assert!(!ir.contains("@HealthController_unused("));
    assert!(!body(&ir, "define void @HealthController_helper(").contains("@Recorder_"));
    assert!(ir.contains("call ptr @HealthController_checkHealth("));
}

#[test]
fn void_fallthrough_and_http_response_cleanup() {
    let mut p =
        load_program(&Path::new(env!("CARGO_MANIFEST_DIR")).join("examples/compose/main.nx"))
            .unwrap();
    p.items.retain(
        |item| !matches!(item, TopLevel::Class(c) if c.name == "App" || c.name == "Logger"),
    );
    for src in [
        include_str!("../../packages/@naxus/http/http-response.nx"),
        r#"class Logger {
            open(): void {}
            close() { return new HttpResponse { status: 201.0, body: "discard", contentType: "" }; }
        }"#,
        r#"class App {
            constructor(private logger: Logger) {}
            @Around(Logger.open, Logger.close)
            noop(): void {}
            @Around(Logger.open, Logger.close)
            handle() { return new HttpResponse { status: 200.0, body: "keep", contentType: "" }; }
            run() { this.noop(); this.handle(); return 0.0; }
        }"#,
    ] {
        p.items.push(match parse_source_file(src).unwrap().decl {
            FileDecl::Class(c) => TopLevel::Class(c),
            FileDecl::Struct(s) => TopLevel::Struct(s),
            _ => unreachable!(),
        });
    }
    let ir = emit_module(&p, DiStorage::Arena).unwrap();
    let noop = body(&ir, "define void @App_noop(");
    assert!(noop.find("@Logger_open(").unwrap() < noop.find("@Logger_close(").unwrap());
    assert_eq!(noop.matches("@naxus_drop_fields_HttpResponse(").count(), 1);
    assert!(noop.ends_with("ret void"));
    let handle = body(&ir, "define ptr @App_handle(");
    assert!(handle.find("@Logger_close(").unwrap() < handle.find("ret ptr %nx.out").unwrap());
    assert!(handle.ends_with("ret ptr %nx.out"));
    assert!(!ir.contains("@naxus.http.response.scratch"));
}
