use super::{Input::*, select};

#[test]
fn only_http_specs_link_curl() {
    let ir = "declare ptr @nx_test_get(ptr)\n  %value = call ptr @nx_test_get(ptr %url)";
    assert!(select(ir, false).unwrap().is_empty());
    assert!(
        select("declare ptr @nx_test_get(ptr)", true)
            .unwrap()
            .is_empty()
    );
    assert_eq!(
        select(ir, true).unwrap(),
        [Flag("-DNX_TEST_HTTP"), Flag("-lcurl")]
    );
}

#[test]
fn plain_ir_has_no_runtime_and_rt_subsumes_console_and_core() {
    assert!(
        select("define i32 @main() { ret i32 0 }", false)
            .unwrap()
            .is_empty()
    );
    let ir = "declare ptr @naxus_json_decode()\ndeclare void @naxus_print_int()\ndeclare i32 @naxus_string_length()";
    assert_eq!(
        select(ir, false).unwrap(),
        [Unit("json"), Unit("list"), Unit("map"), Unit("rt")]
    );
}

#[test]
fn pool_requires_request_context_but_direct_libpq_does_not() {
    assert!(select("declare ptr @nxpq_open()", false).is_err());
    assert_eq!(
        select("declare ptr @PQconnectdb(ptr)", false).unwrap(),
        [Libpq]
    );
}
