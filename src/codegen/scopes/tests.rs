use crate::codegen::{DiStorage, emit_module};
use naxus_syntax::ast::{FileDecl, Program, TopLevel};
use naxus_syntax::parse_source_file;
use std::io::Write;
use std::process::{Command, Stdio};

fn program(classes: &[&str]) -> Program {
    let items = classes
        .iter()
        .map(|source| {
            let FileDecl::Class(class) = parse_source_file(source).unwrap().decl else {
                panic!()
            };
            TopLevel::Class(class)
        })
        .collect();
    Program {
        items,
        module_exports: vec![],
        resources: Default::default(),
        direct_imports: Default::default(),
        imported_module_bindings: Default::default(),
    }
}

fn nested_scopes() -> Program {
    program(&[
        include_str!("../../../packages/@naxus/di/scoped.nx"),
        include_str!("../../../packages/@naxus/di/app-scope.nx"),
        "class Kind {}",
        "class Empty {}",
        "class Shared { private total: double;
            bump(): double { this.total = this.total + 0.5 + 0.5; return this.total; }
        }",
        "@Scoped(Kind) class Counter {
            private count: double;
            constructor(private shared: Shared) {}
            next(tmp0: double): double { this.count = this.count + tmp0; return this.count; }
            many(entry: double): double { return this.shared.bump() + entry; }
        }",
        "class App {
            constructor(private factory: AppScope) {}
            maybe(flag: double): double {
                for (; flag > 0.0; ) {
                    { this.factory.withScope<Empty>(unused => {}); }
                    return 1.0;
                }
                return 0.0;
            }
            run() {
                let total = 0.0;
                for (let i = 0.0; i < 2.0; i = i + 1.0) {
                    if (i >= 0.0) {
                        this.factory.withScope<Kind>(outer => {
                            total = total + outer.resolve<Counter>().next(1.0);
                            this.factory.withScope<Kind>(inner => {
                                total = total + inner.resolve<Counter>().next(1.0);
                                total = total + outer.resolve<Counter>().next(1.0);
                                total = total + inner.resolve<Counter>().many(0.0);
                            });
                            total = total + outer.resolve<Counter>().next(1.0);
                        });
                    }
                }
                return total + this.maybe(1.0) + this.maybe(0.0);
            }
        }",
    ])
}

#[test]
fn scoped_classes_use_one_definition_in_both_storage_modes() {
    let program = nested_scopes();
    for mode in [DiStorage::Arena, DiStorage::Stack] {
        let ir = emit_module(&program, mode).unwrap();
        assert_eq!(ir.matches("%Counter = type { double, ptr }").count(), 1);
        assert_eq!(ir.matches("define void @Counter_init(").count(), 1);
        assert_eq!(ir.matches("call void @Counter_init(").count(), 2);
        assert_eq!(ir.matches("call void @Shared_init(").count(), 1);
        assert!(ir.contains("%AppScope = type { ptr }"));
        let expected_arenas = 3 + usize::from(matches!(mode, DiStorage::Arena));
        assert_eq!(ir.matches(" = call ptr @malloc(").count(), expected_arenas);
        for function in ir.split("\ndefine ") {
            for arena in function.lines().filter_map(|line| {
                line.trim()
                    .split_once(" = call ptr @malloc(")
                    .map(|(ptr, _)| ptr)
            }) {
                assert!(
                    function.contains(&format!("icmp eq ptr {arena}, null"))
                        || function.contains(&format!("icmp ne ptr {arena}, null"))
                );
                assert_eq!(
                    function
                        .matches(&format!("call void @free(ptr {arena})"))
                        .count(),
                    1
                );
            }
        }
    }
}

#[test]
fn app_scope_named_user_class_has_no_hidden_state_without_openings() {
    let program = program(&[
        "class AppScope { private value: double; read(): double { return this.value; } }",
        "class App { constructor(private factory: AppScope) {}
            run() { return this.factory.read(); } }",
    ]);
    let ir = emit_module(&program, DiStorage::Arena).unwrap();
    assert!(ir.contains("%AppScope = type { double }"));
    assert!(!ir.contains("%app.providers"));
}

#[test]
#[ignore = "requires LLVM lli on PATH (mise exec -- cargo test nested_scope_execution -- --ignored)"]
fn nested_scope_execution() {
    let program = nested_scopes();
    for mode in [DiStorage::Arena, DiStorage::Stack] {
        let ir = emit_module(&program, mode).unwrap();
        let mut lli = Command::new("lli")
            .arg("-")
            .stdin(Stdio::piped())
            .spawn()
            .unwrap();
        lli.stdin.take().unwrap().write_all(ir.as_bytes()).unwrap();
        // Child-local increments: 2 * (1 + 1 + 2 + 3); shared bumps: 1 + 2;
        // the two early-return loops contribute 1 + 0.
        assert_eq!(lli.wait().unwrap().code(), Some(18), "{mode:?}");
    }
}
