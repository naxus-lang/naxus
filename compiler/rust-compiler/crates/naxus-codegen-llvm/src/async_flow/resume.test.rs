use crate::{Expr, FunctionEmitter, ValType};
use naxus_syntax::resume::*;

fn apply(emit: &mut FunctionEmitter<'_>, op: &str, args: &[i64]) -> Result<(), String> {
    let args = args.iter().copied().map(Expr::Int).collect::<Vec<_>>();
    emit.resume_op(op, &args).map(|_| ())
}

#[test]
fn malformed_checkpoints_fail_before_emitting_ir() {
    let mut literals = vec![];
    let mut emit = FunctionEmitter::new_inner(
        &[],
        Default::default(),
        None,
        None,
        ValType::Void,
        &mut literals,
        false,
    );
    let before = emit.finish_body();
    for (op, args) in [
        (GROUP, &[1, 2][..]),
        (GROUP, &[1, 0, 1]),
        (GROUP, &[1, 2, 3]),
        (NESTED, &[2, 4, 0, 1, 0, 1]),
        (WAIT, &[1, 2, 3]),
        (TASK, &[1, -1, 0]),
        (DONE, &[1, 0]),
        (JOIN, &[1, 2]),
        (PAUSE, &[1, 2, 3, 4]),
    ] {
        assert!(apply(&mut emit, op, args).is_err(), "{op}");
    }
    assert!(
        emit.resume_op(
            TASK,
            &[Expr::Int(1), Expr::String("x".into()), Expr::Int(2)]
        )
        .is_err()
    );
    assert!(emit.flow.group.is_none());
    assert_eq!(before, emit.finish_body());
}

#[test]
fn nested_group_restores_parent_and_drops_later_siblings_on_failure() {
    let mut literals = vec![];
    let mut emit = FunctionEmitter::new_inner(
        &[],
        Default::default(),
        None,
        None,
        ValType::Void,
        &mut literals,
        false,
    );
    apply(&mut emit, GROUP, &[9, 2, 0]).unwrap();
    apply(&mut emit, TASK, &[9, 0, 1]).unwrap();
    apply(&mut emit, NESTED, &[3, 2, 0, 9, 0, 1]).unwrap();
    apply(&mut emit, TASK, &[3, 0, 0]).unwrap();
    emit.flow
        .group
        .as_mut()
        .unwrap()
        .defer_failure(emit.body.current(), emit.body.offset());
    emit.emit_line("  ; failure exit".into());
    apply(&mut emit, DONE, &[3, 0]).unwrap();
    apply(&mut emit, TASK, &[3, 1, 0]).unwrap();
    emit.own_string_slot("inner", "%inner");
    apply(&mut emit, DONE, &[3, 1]).unwrap();
    apply(&mut emit, JOIN, &[3, 2]).unwrap();
    assert_eq!(emit.flow.group.as_ref().unwrap().event_group.0, 9);
    apply(&mut emit, DONE, &[9, 0]).unwrap();
    apply(&mut emit, TASK, &[9, 1, 0]).unwrap();
    emit.own_string_slot("outer", "%outer");
    apply(&mut emit, DONE, &[9, 1]).unwrap();
    apply(&mut emit, JOIN, &[9, 2]).unwrap();
    assert!(emit.flow.group.is_none());
    let ir = emit.finish_body();
    assert!(ir.contains("store i32 1, ptr %async.9.0.pc"));
    let (before_exit, _) = ir.split_once("; failure exit").unwrap();
    for slot in ["%inner", "%outer"] {
        assert_eq!(
            before_exit
                .matches(&format!("load ptr, ptr {slot}"))
                .count(),
            1
        );
    }
}
