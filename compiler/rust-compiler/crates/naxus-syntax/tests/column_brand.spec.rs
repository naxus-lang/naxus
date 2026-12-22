use naxus_syntax::monomorph_struct_name;
#[test]
fn literal_arguments_distinguish_otherwise_identical_structs() {
    let field = |name: &str| monomorph_struct_name("Field", &[format!("{name:?}"), "int".into()]);
    assert_ne!(field("users"), field("posts"));
}
