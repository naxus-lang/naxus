use super::{InputMode, Partition, parse};

fn flags(args: &str) -> Vec<String> {
    args.split_whitespace().map(str::to_owned).collect()
}

#[test]
fn parse_options_independently_of_order() {
    let (path, options) = parse(&flags(
        "--partition calls -o obj --parse-jobs 3 --emit-units 2",
    ))
    .unwrap();
    assert_eq!(path.unwrap(), std::path::Path::new("obj"));
    assert_eq!(options.units, 2);
    assert!(matches!(options.input, InputMode::Parallel(3)));
    assert!(matches!(options.partition, Partition::Calls));
}

#[test]
fn reject_ambiguous_or_incomplete_settings() {
    for args in [
        "-o first --output second",
        "--incremental --parse-jobs 2",
        "--parse-jobs 2 --incremental",
        "--emit-units 2",
        "--partition di",
        "--entry main --async-driver clock",
        "--runtime",
        "--emit-units 2 -o",
    ] {
        assert!(parse(&flags(args)).is_err(), "{args}");
    }
}
