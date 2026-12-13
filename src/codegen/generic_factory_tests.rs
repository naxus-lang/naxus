use super::{DiStorage, emit_module};
use naxus_syntax::load_program;
use std::path::Path;

#[test]
fn generic_factory_call_reduces_without_allocating_the_object() {
    let program = load_program(
        &Path::new(env!("CARGO_MANIFEST_DIR")).join("examples/generic-factory/main.nx"),
    )
    .unwrap();
    let ir = emit_module(&program, DiStorage::Arena).unwrap();
    let run = ir
        .split("define double @App_run(")
        .nth(1)
        .unwrap()
        .split("\n}")
        .next()
        .unwrap();
    assert!(
        run.contains("ret double 3.000000e+00") || run.contains("ret double 3."),
        "{run}"
    );
    assert!(!ir.contains("%Box"));
    assert!(!ir.contains("@Maker_make"));
    assert!(!ir.contains("@Box_get"));
}
