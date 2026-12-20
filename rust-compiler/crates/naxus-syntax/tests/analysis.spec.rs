use naxus_syntax::{CheckedProgram, analysis};
use std::path::Path;

fn example(name: &str) -> CheckedProgram {
    let mut phases = Vec::new();
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../../examples")
        .join(name)
        .join("main.nx");
    let checked = analysis::analyze_file(&path, |_| {}, |phase| phases.push(phase)).unwrap();
    assert_eq!(phases, ["load", "resolve", "check"]);
    checked
}

#[test]
fn async_source_retains_the_original_result() {
    let program = example("async");
    let source = program.source_method("App", "load").unwrap();
    assert!(source.is_async);
    assert_eq!(source.return_type_name.as_deref(), Some("Future<int>"));
    let lowered = program.lowered().classes["App"]
        .methods
        .iter()
        .find(|m| m.name == "load")
        .unwrap();
    assert!(!lowered.is_async);
    assert_eq!(lowered.return_type_name.as_deref(), Some("int"));
    assert!(program.source_method("App", "missing").is_none());
}

#[test]
fn distinct_instantiations_share_the_source_template() {
    let program = example("generic-methods");
    let mut symbols = program.lowered().classes["App"]
        .methods
        .iter()
        .filter(|m| m.name.starts_with("firstOr.generic."));
    let a = symbols.next().unwrap();
    let b = symbols.next().unwrap();
    assert_ne!(a.name, b.name);
    let source = program.source_method("App", &a.name).unwrap();
    assert_eq!(source.name, "firstOr");
    assert_eq!(source.type_params, ["T"]);
    assert!(std::ptr::eq(
        source,
        program.source_method("App", &b.name).unwrap()
    ));
}

mod support;

#[test]
fn checked_overloads_are_local_to_one_program_and_use_concrete_argument_types() {
    use naxus_syntax::ValType::{Bool, Double, Int};
    let project = support::TempNx::new("checked-overloads");
    let main = project.write(
        "main.nx",
        r#"class App {
        choose(x: int): int { return x; }
        choose(x: double): double { return x; }
        choose(x: boolean): boolean { return x; }
        select<T>(x: T): T { return this.choose(x); }
        run() {
            let a: int = this.select(1);
            let b: double = this.select(2.0);
            return this.choose(b);
        }
    }"#,
    );
    let checked = analysis::analyze_file(&main, |_| {}, |_| {}).unwrap();
    for (arg, symbol) in [(Int, "choose.0"), (Double, "choose.1")] {
        assert_eq!(
            checked.resolved_overload("App", "choose", &[arg]),
            Some(symbol)
        );
        assert_eq!(checked.source_method("App", symbol).unwrap().name, "choose");
    }
    assert_eq!(checked.resolved_overload("App", "choose", &[Bool]), None);
    assert_eq!(checked.resolved_overload("App", "select", &[Int]), None);
    assert_eq!(checked.resolved_overload("Other", "choose", &[Int]), None);
    project.write("main.nx", "class App { run() { return 0.0; } }");
    let other = analysis::analyze_file(&main, |_| {}, |_| {}).unwrap();
    assert_eq!(other.resolved_overload("App", "choose", &[Int]), None);
}

#[test]
fn parse_jobs_checks_the_boundary_before_starting_workers() {
    use naxus_syntax::load::{MAX_PARSE_JOBS, Work, load_parallel};
    let entry = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../examples/numeric/main.nx");
    for jobs in [1, MAX_PARSE_JOBS] {
        load_parallel(&entry, jobs, &mut Work::default()).unwrap();
    }
    for jobs in [0, MAX_PARSE_JOBS + 1] {
        let error = load_parallel(&entry, jobs, &mut Work::default())
            .err()
            .unwrap();
        assert_eq!(error, format!("解析並列度は 1〜{MAX_PARSE_JOBS} です"));
    }
}
