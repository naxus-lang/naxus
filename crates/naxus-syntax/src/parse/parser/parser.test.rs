use super::*;
#[test]
fn parse_console_log_in_method() {
    let src = r#"
class Foo {
  run() {
    console.log(1);
    return 1;
  }
}
"#;
    let file = parse_source_file(src).expect("parse");
    assert_eq!(
        match file.decl {
            FileDecl::Class(c) => c.name,
            _ => panic!("expected class"),
        },
        "Foo"
    );
}

#[test]
fn parse_import_and_class() {
    let src = r#"
import { SumService } from './sum-service.nx';
class App {
  constructor(private sum: SumService) {}
  run() { return this.sum.compute(); }
}
"#;
    let file = parse_source_file(src).expect("parse");
    assert_eq!(file.imports.len(), 1);
    assert_eq!(
        match file.decl {
            FileDecl::Class(c) => c.name,
            _ => panic!("expected class"),
        },
        "App"
    );
}

#[test]
fn parse_method_decorator_get() {
    let src = r#"class C {
  constructor() {}
  @Get("/")
  m() {
    return 0;
  }
}"#;
    let file = parse_source_file(src).expect("parse");
    let methods = match file.decl {
        FileDecl::Class(c) => c.methods,
        _ => panic!("expected class"),
    };
    assert_eq!(methods.len(), 1);
    assert_eq!(methods[0].name, "m");
    assert_eq!(methods[0].decorators.len(), 1);
    assert_eq!(methods[0].decorators[0].name, "Get");
    assert!(methods[0].decorators[0].paren);
}

#[test]
fn parse_meta_decorator_on_class() {
    let src = r#"@decorator()
class Get {
  constructor(path: string) {
  }
}"#;
    let file = parse_source_file(src).expect("parse");
    let class = match file.decl {
        FileDecl::Class(c) => c,
        _ => panic!("expected class"),
    };
    assert_eq!(class.decorators.len(), 1);
    assert!(class.decorators[0].paren);
    assert_eq!(class.decorators[0].name, "decorator");
}

#[test]
fn parse_struct_list_and_map_fields() {
    let src = r#"struct Row {
  id: int;
  tags?: List<string>;
  meta?: Map<string, string>;
}"#;
    let file = parse_source_file(src).expect("parse");
    let decl = match file.decl {
        FileDecl::Struct(s) => s,
        _ => panic!("expected struct"),
    };
    assert_eq!(decl.name, "Row");
    assert_eq!(decl.fields.len(), 3);
    assert_eq!(decl.fields[1].type_name, "List");
    assert_eq!(decl.fields[1].type_args, vec!["string"]);
    assert!(decl.fields[1].nullable);
    assert_eq!(decl.fields[2].type_name, "Map");
    assert_eq!(decl.fields[2].type_args, vec!["string", "string"]);
}

#[test]
fn parse_variadic_method_param() {
    let src = r#"class C {
  select(...cols: column): C {
    return this;
  }
}"#;
    parse_source_file(src).expect("parse variadic method");
}

#[test]
fn parse_spread_fields_and_identity() {
    let src = "struct Result<N, R, S> {
            from: N;
            ...R: Tag<N, _>;
            ...S;
        }";
    let FileDecl::Struct(st) = parse_source_file(src).unwrap().decl else {
        panic!()
    };
    assert_eq!(st.fields[0].name, "from");
    assert_eq!(st.fields[0].spread_source(), None);
    let mapped = &st.fields[1];
    assert_eq!(mapped.name, "...R");
    assert_eq!(mapped.spread_source(), Some("R"));
    assert!(!mapped.nullable);
    assert_eq!(mapped.type_name, "Tag");
    assert_eq!(mapped.type_args, ["N", "_"]);
    let identity = &st.fields[2];
    assert_eq!(identity.spread_source(), Some("S"));
    assert_eq!(identity.type_name, "_");
    assert!(identity.type_args.is_empty());

    let src = "struct Tags<R> { ...R: Tag<_>; }";
    let FileDecl::Struct(st) = parse_source_file(src).unwrap().decl else {
        panic!()
    };
    assert_eq!(st.fields[0].type_args, ["_"]);
}

#[test]
fn parse_namespace_field_map() {
    let src = "namespace Factory {
            make<N, R>(name: N, items: Tags<R>): Result<N, R> {
                return new Result<N, R> {
                    from: name,
                    ...items.mapFields((key, _item, index) =>
                        new Tag<N, _> { rank: index }
                    ),
                };
            }
        }";
    let FileDecl::Class(ns) = parse_source_file(src).unwrap().decl else {
        panic!()
    };
    assert_eq!(ns.kind, DeclKind::Namespace);
    let method = &ns.methods[0];
    assert_eq!(method.type_params, ["N", "R"]);
    assert_eq!(method.return_type_name.as_deref(), Some("Result<N, R>"));
    let Stmt::Return(Expr::New {
        struct_fields,
        field_map: Some(map),
        ..
    }) = &method.body.stmts[0]
    else {
        panic!()
    };
    assert_eq!(struct_fields.len(), 1);
    assert_eq!(struct_fields[0].0, "from");
    assert_eq!(map.source, "items");
    assert_eq!(map.bindings, ["key", "_item", "index"]);
    let Expr::New {
        type_args,
        struct_fields,
        field_map: None,
        ..
    } = &map.body
    else {
        panic!()
    };
    assert_eq!(type_args, &["N", "_"]);
    assert!(matches!(&struct_fields[0].1, Expr::Variable { name, .. } if name == "index"));
}

#[test]
fn parse_object_and_nested_generic_methods() {
    let src = "object Cursor<N, R> {
            private data: Pair<N, R>;
            step(...items: Tag<N, ?>): Cursor<N, R> { return this; }
        }";
    let FileDecl::Class(obj) = parse_source_file(src).unwrap().decl else {
        panic!()
    };
    assert_eq!(obj.kind, DeclKind::Object);
    assert_eq!(obj.type_params, ["N", "R"]);
    assert_eq!(obj.instance_fields[0].type_name, "Pair<N, R>");
    assert_eq!(obj.methods[0].params[0].type_name, "Tag<N, ?>");
    assert!(obj.methods[0].params[0].is_variadic);
    assert!(obj.methods[0].type_params.is_empty());

    let src = "class Service {
            from<N, R>(input: Box<Pair<N, R>>) {
                if (this.count < limit) { return this.from<Pair<N, R>, R>(input); }
                return new Box<Pair<N, R>> { data: input };
            }
        }";
    let FileDecl::Class(service) = parse_source_file(src).unwrap().decl else {
        panic!()
    };
    assert_eq!(service.kind, DeclKind::Class);
    let method = &service.methods[0];
    assert_eq!(method.name, "from");
    assert_eq!(method.type_params, ["N", "R"]);
    assert_eq!(method.params[0].type_name, "Box<Pair<N, R>>");
    let Stmt::If {
        cond, then_branch, ..
    } = &method.body.stmts[0]
    else {
        panic!()
    };
    assert!(matches!(cond, Expr::Binary { op, .. } if op == "<"));
    let Stmt::Return(Expr::MethodCall { type_args, .. }) = &then_branch.stmts[0] else {
        panic!()
    };
    assert_eq!(type_args, &["Pair<N, R>", "R"]);
    let Stmt::Return(Expr::New { type_args, .. }) = &method.body.stmts[1] else {
        panic!()
    };
    assert_eq!(type_args, &["Pair<N, R>"]);
}

#[test]
fn reject_invalid_declarations() {
    for src in [
        "object X { constructor() {} }",
        "namespace X { constructor() {} }",
        "namespace X { private x: int; }",
        "namespace X { x: int; }",
        "namespace X { m() { return this; } }",
        "namespace X { m() { this.a.withScope<S>(s => {}); } }",
        "class X { make<?>() {} }",
        "class X { make<T, T>() {} }",
        "class X { make<T<R>>() {} }",
        "struct X<_> { x: int; }",
        "struct X { x: _; }",
        "struct X { x: Box<Pair<int, _>>; }",
        "struct X<T> { ..._; }",
        "struct X<T> { ...: Box<_>; }",
        "struct X<T> { ...T?: Box<_>; }",
        "struct X<T> { ...T: ; }",
        "struct X<T> { ...T: Box<_>; x: Box<_>; }",
        "struct X<T> { ...T: Box<_<T>>; }",
        "struct X<T> { ...T: Box<_; }",
        "struct X<T> { ...T }",
    ] {
        assert!(parse_source_file(src).is_err(), "{src}");
    }
}

#[test]
fn reject_invalid_value_spreads() {
    for expr in [
        "new X<_> { x: 1 }",
        "{ ...xs.mapFields((k, v, i) => i) }",
        "new X { ...xs }",
        "new X { ...xs.map((k, v, i) => i) }",
        "new X { ...xs.mapFields((k, v) => v) }",
        "new X { ...xs.mapFields((k, v, i, j) => i) }",
        "new X { ...xs.mapFields((k, k, i) => i) }",
        "new X { ...xs.mapFields((k, v, i) i) }",
        "new X { ...xs.mapFields((k, v, i) => ) }",
        "new X { ...xs.mapFields((k, v, i) => i), ...ys.mapFields((k, v, i) => i) }",
        "new X { ...xs.mapFields((k, v, i) => i), y: new Y<_> { y: 1 } }",
    ] {
        let src = format!("let x = {expr};");
        assert!(parse_source_file(&src).is_err(), "{src}");
    }
}
#[test]
fn scalar_diagnostics_at_eof_and_after_unicode() {
    for (src, expected) in [
        ("class X {\n // 終\n  ", (3, 3)),
        ("class X {\n a(){return '猫' + ;}}", (2, 19)),
        ("// 猫\n  @☃", (2, 4)),
    ] {
        let e = Parser::new(src)
            .and_then(|mut p| p.parse_source_file())
            .unwrap_err();
        assert_eq!((e.line, e.column), expected);
    }
}

#[test]
fn deep_recursion_reports_the_token_even_on_a_small_thread_stack() {
    let text = format!(
        "class App {{ run() {{ return {}1{}; }} }}",
        "(".repeat(2048),
        ")".repeat(2048)
    );
    let failure = std::thread::Builder::new()
        .stack_size(2 * 1024 * 1024)
        .spawn(move || Parser::new(&text).unwrap().parse_source_file().unwrap_err())
        .unwrap()
        .join()
        .unwrap();
    assert_eq!(failure.message, "構文の入れ子が深すぎます");
    assert_eq!(failure.line, 1);
    assert!(failure.column > 1);
}
