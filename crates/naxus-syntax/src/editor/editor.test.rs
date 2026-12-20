use super::*;

fn example(text: &str, query_type: Query) -> Answer {
    let offset = text.find('|').unwrap();
    query(
        Path::new("sample.nx"),
        None,
        &text.replace('|', ""),
        offset,
        query_type,
    )
}

#[test]
fn lexical_scope_and_parameters() {
    let src = "class Sample { echo(arg: int): int { if (arg > 0) { let hidden = 1; } let visible: int = 2; return |arg; } }";
    let result = example(src, Query::Complete);
    let has = |name| result.symbols.iter().any(|s| s.name == name);
    assert!(has("arg") && has("visible") && !has("hidden"));
    assert_eq!(example(src, Query::Inspect).symbols[0].detail, "arg: int");
}

#[test]
fn active_parameter_skips_nested_commas() {
    let src = r#"class Sample { join(a: string, b: string): string { return b; }
        run() { return this.join(this.join("a,b", "c"), |"d"); } }"#;
    let answer = example(src, Query::Call);
    assert_eq!(answer.argument, 1);
    assert_eq!(answer.symbols[0].parameters, ["a: string", "b: string"]);
}

#[test]
fn private_fields_require_this() {
    let src = "class Sample { private n: int; run(other: Sample) { return other.|run(other); } }";
    assert!(
        !example(src, Query::Complete)
            .symbols
            .iter()
            .any(|s| s.name == "n")
    );
    assert!(
        example(&src.replace("other.", "this."), Query::Complete)
            .symbols
            .iter()
            .any(|s| s.name == "n")
    );
}

#[test]
fn incomplete_import_and_test_scopes() {
    let text = "import { T } from '@naxus/test';";
    let labels = |file: &str| {
        query(Path::new(file), None, text, 9, Query::Complete)
            .symbols
            .into_iter()
            .map(|s| s.name)
            .collect::<Vec<_>>()
    };
    assert!(labels("sample.test.nx").contains(&"Mock".to_string()));
    assert!(!labels("sample.spec.nx").contains(&"Mock".to_string()));
    assert!(labels("sample.spec.nx").contains(&"TestApp".to_string()));
    assert!(labels("sample.nx").is_empty());
    for offset in 0..=text.len() {
        query(Path::new("sample.nx"), None, text, offset, Query::Complete);
    }
    assert_eq!(
        example("import { X } from '@na|", Query::Complete).symbols[0].name,
        "@naxus/"
    );
}
