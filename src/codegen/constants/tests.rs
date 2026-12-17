use crate::codegen::{DiStorage, emit_module};
use naxus_syntax::ast::{FileDecl, Program, TopLevel};
use naxus_syntax::parse_source_file;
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

#[test]
fn transitive_calls_fold_without_changing_arena_or_stack_abi() {
    let p = program(&[
        "class Leaf { answer(): int { let x = 7; x = x * 3; return x; } }",
        "class Mid { constructor(private leaf: Leaf) {} twice(): int { return this.leaf.answer() + this.leaf.answer(); } }",
        "class App { constructor(private mid: Mid) {} run() { console.log(this.mid.twice()); return 0.0; } }",
    ]);
    let ir = emit_module(&p, DiStorage::Arena).unwrap();
    assert!(ir.contains("@naxus_console_log_int(i64 42)"));
    assert!(!ir.contains("@Leaf_") && !ir.contains("@Mid_"));
    assert!(ir.contains("@malloc(i64 24)") && ir.contains("arena.oom:"));
    let stack = emit_module(&p, DiStorage::Stack).unwrap();
    assert!(stack.contains("@Leaf_answer") && stack.contains("@Mid_twice"));
}

#[test]
fn shared_provider_remains_live_through_effectful_method() {
    let p = program(&[
        "class Leaf { get(): int { return 7; } log(): int { console.log(8); return 9; } }",
        "class Pure { constructor(private leaf: Leaf) {} get(): int { return this.leaf.get(); } }",
        "class Mixed { constructor(private leaf: Leaf) {} get(): int { return this.leaf.get() + this.leaf.log(); } }",
        "class App { constructor(private pure: Pure, private mixed: Mixed) {} run() { console.log(this.pure.get() + this.mixed.get()); return 0.0; } }",
    ]);
    let ir = emit_module(&p, DiStorage::Arena).unwrap();
    assert!(ir.contains("call void @Leaf_init") && ir.contains("call i64 @Leaf_log"));
    assert!(!ir.contains("@Leaf_get"));
    assert!(ir.contains("@naxus_console_log_int(i64 8)"));
}

#[test]
fn double_rounding_and_integer_overflow_match_lowering() {
    let p = program(&[
        "class Calc { exact(): double { return 3.0 * 2.0; } precise(): double { return 10000000.0 + 1.0; } wrap(): int { return 9223372036854775807 + 1; } }",
        "class App { constructor(private calc: Calc) {} run() { console.log(this.calc.wrap()); return this.calc.exact() + this.calc.precise(); } }",
    ]);
    let ir = emit_module(&p, DiStorage::Arena).unwrap();
    assert!(ir.contains("call double @Calc_precise") && !ir.contains("@Calc_exact"));
    assert!(ir.contains("@naxus_console_log_int(i64 -9223372036854775808)"));
}

#[test]
fn mutable_state_disables_pruning() {
    let p = program(&[
        "class Counter { private n: double; value(): double { return 2.0; } bump(): double { this.n = this.n + 1.0; return this.n; } }",
        "class App { constructor(private counter: Counter) {} run() { return this.counter.value() + this.counter.bump(); } }",
    ]);
    let ir = emit_module(&p, DiStorage::Arena).unwrap();
    assert!(ir.contains("@Counter_value") && ir.contains("@Counter_bump"));
}
