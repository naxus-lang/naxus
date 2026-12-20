use naxus_codegen_llvm::{DiStorage, Output, Partition, emit_checked, emit_units};
use naxus_syntax::analysis::analyze_file;
use std::path::Path;

#[test]
fn signed_and_unsigned_shifts_survive_unit_partitioning() {
    let input = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../examples/numeric/main.nx");
    let program = analyze_file(&input, |_| {}, |_| {}).unwrap();
    let single = emit_checked(&program, DiStorage::Arena).unwrap();
    let parts = emit_units(
        &program,
        DiStorage::Arena,
        2,
        Partition::Hash,
        Output::default(),
    )
    .unwrap();
    assert_eq!(parts.len(), 2);
    let split = parts.concat();
    for instruction in ["ashr i32 ", "lshr i64 ", "sext i32 ", "zext i32 "] {
        let count = single.matches(instruction).count();
        assert!(count > 0, "missing {instruction}");
        assert_eq!(count, split.matches(instruction).count(), "{instruction}");
    }
    for count in [0, 65] {
        assert!(
            emit_units(
                &program,
                DiStorage::Arena,
                count,
                Partition::Hash,
                Output::default()
            )
            .is_err()
        );
    }
}
