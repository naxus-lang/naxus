use super::Body;

#[test]
fn numbering_and_allocations_are_local_to_one_function() {
    let mut body = Body::new();
    assert_eq!(body.fresh_tmp(), "%tmp.0");
    let label = body.fresh_label("next");
    body.emit_line(format!("  br label %{label}"));
    body.start_block(label);
    assert_eq!(body.fresh_tmp(), "%tmp.1");
    body.alloca("  %x = alloca i32".into());
    body.emit_line("  ret void".into());
    assert_eq!(
        body.render(false),
        "method.entry:\n  %x = alloca i32\n  br label %next.0\n\nnext.0:\n  ret void\n"
    );
    let mut next = Body::new();
    assert_eq!(next.fresh_tmp(), "%tmp.0");
    assert_eq!(next.fresh_label("next"), "next.0");
    assert_eq!(next.render(false), "method.entry:\n");
}
