use super::*;

pub(super) fn inject_runtime_externs(
    extern_fns: &mut std::collections::HashMap<String, FunctionAst>,
) {
    let eq = FunctionAst {
        name: "naxus_string_eq".to_string(),
        params: vec![
            MethodParam {
                name: "a".to_string(),
                type_name: "string".to_string(),
                is_variadic: false,
            },
            MethodParam {
                name: "b".to_string(),
                type_name: "string".to_string(),
                is_variadic: false,
            },
        ],
        return_type_name: "double".to_string(),
        body: None,
        is_extern: true,
        c_abi: false,
        borrowed_from: None,
        counted_by: None,
    };
    extern_fns.entry(eq.name.clone()).or_insert(eq);
    let route_match_int = FunctionAst {
        name: "naxus_http_route_param_match_int".to_string(),
        params: vec![
            MethodParam {
                name: "pattern".to_string(),
                type_name: "string".to_string(),
                is_variadic: false,
            },
            MethodParam {
                name: "path".to_string(),
                type_name: "string".to_string(),
                is_variadic: false,
            },
        ],
        return_type_name: "double".to_string(),
        body: None,
        is_extern: true,
        c_abi: false,
        borrowed_from: None,
        counted_by: None,
    };
    extern_fns
        .entry(route_match_int.name.clone())
        .or_insert(route_match_int);
    let route_match = FunctionAst {
        name: "naxus_http_route_param_match".to_string(),
        params: vec![
            MethodParam {
                name: "pattern".to_string(),
                type_name: "string".to_string(),
                is_variadic: false,
            },
            MethodParam {
                name: "path".to_string(),
                type_name: "string".to_string(),
                is_variadic: false,
            },
        ],
        return_type_name: "double".to_string(),
        body: None,
        is_extern: true,
        c_abi: false,
        borrowed_from: None,
        counted_by: None,
    };
    extern_fns
        .entry(route_match.name.clone())
        .or_insert(route_match);
    let route_int = FunctionAst {
        name: "naxus_http_route_param_int".to_string(),
        params: vec![
            MethodParam {
                name: "pattern".to_string(),
                type_name: "string".to_string(),
                is_variadic: false,
            },
            MethodParam {
                name: "path".to_string(),
                type_name: "string".to_string(),
                is_variadic: false,
            },
        ],
        return_type_name: "int".to_string(),
        body: None,
        is_extern: true,
        c_abi: false,
        borrowed_from: None,
        counted_by: None,
    };
    extern_fns
        .entry(route_int.name.clone())
        .or_insert(route_int);
    let route_string = FunctionAst {
        name: "naxus_http_route_param_string".to_string(),
        params: vec![
            MethodParam {
                name: "pattern".to_string(),
                type_name: "string".to_string(),
                is_variadic: false,
            },
            MethodParam {
                name: "path".to_string(),
                type_name: "string".to_string(),
                is_variadic: false,
            },
        ],
        return_type_name: "string".to_string(),
        body: None,
        is_extern: true,
        c_abi: false,
        borrowed_from: None,
        counted_by: None,
    };
    extern_fns
        .entry(route_string.name.clone())
        .or_insert(route_string);
    let parse_query = FunctionAst {
        name: "naxus_http_parse_query".to_string(),
        params: vec![MethodParam {
            name: "query".to_string(),
            type_name: "string".to_string(),
            is_variadic: false,
        }],
        return_type_name: "native".to_string(),
        body: None,
        is_extern: true,
        c_abi: false,
        borrowed_from: None,
        counted_by: None,
    };
    extern_fns
        .entry(parse_query.name.clone())
        .or_insert(parse_query);
    let http_get = FunctionAst {
        name: "naxus_http_get".to_string(),
        params: vec![MethodParam {
            name: "url".to_string(),
            type_name: "string".to_string(),
            is_variadic: false,
        }],
        return_type_name: "string".to_string(),
        body: None,
        is_extern: true,
        c_abi: false,
        borrowed_from: None,
        counted_by: None,
    };
    extern_fns.entry(http_get.name.clone()).or_insert(http_get);
}
