#[test]
fn escapes_xml_attributes_and_discards_forbidden_controls() {
    assert_eq!(super::xml("猫&<a>\u{1b}\"\n"), "猫&amp;&lt;a&gt;&quot;\n");
}
