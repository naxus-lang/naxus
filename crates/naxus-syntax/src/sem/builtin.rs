//! 組み込みクラス・ランタイム（import 不要）。

use crate::ast::{
    Block, ClassDecl, DeclKind, MethodDecl, MethodParam, Stmt, StructDecl, StructField,
};

pub const MAP_BUILTIN: &str = "Map";
pub const LIST_BUILTIN: &str = "List";
pub const PG_CONNECTION_BUILTIN: &str = "PgConnection";

/// 組み込み `Map` の `setPoint` / `getPointInto` 型検査用（ユーザーが定義していないときのみ注入）。
pub fn synthetic_point_struct() -> StructDecl {
    StructDecl {
        is_view: false,
        variants: Vec::new(),
        application: None,
        decorators: vec![],
        name: "Point".to_string(),
        type_params: vec![],
        fields: vec![
            StructField {
                name: "x".to_string(),
                type_name: "double".to_string(),
                nullable: false,
                type_args: vec![],
            },
            StructField {
                name: "y".to_string(),
                type_name: "double".to_string(),
                nullable: false,
                type_args: vec![],
            },
        ],
    }
}

pub fn synthetic_map_class() -> ClassDecl {
    let stub = |name: &str, params: Vec<(&str, &str)>, ret_stmt: Stmt| MethodDecl {
        is_async: false,
        flow: false,
        span: None,
        name: name.to_string(),
        type_params: vec![],
        decorators: vec![],
        params: params
            .into_iter()
            .map(|(n, ty)| MethodParam {
                name: n.to_string(),
                type_name: ty.to_string(),
                is_variadic: false,
            })
            .collect(),
        return_type_name: None,
        body: Block {
            spans: vec![],
            stmts: vec![ret_stmt],
        },
    };
    ClassDecl {
        source: None,
        kind: DeclKind::Class,
        name: MAP_BUILTIN.to_string(),
        type_params: vec![],
        decorators: vec![],
        instance_fields: vec![],
        ctor_params: vec![],
        methods: vec![
            stub(
                "setString",
                vec![("key", "string"), ("v", "string")],
                Stmt::Return(crate::ast::Expr::Number(0.0)),
            ),
            stub(
                "getString",
                vec![("key", "string")],
                Stmt::Return(crate::ast::Expr::String(String::new())),
            ),
            stub(
                "setPoint",
                vec![("key", "string"), ("p", "Point")],
                Stmt::Return(crate::ast::Expr::Number(0.0)),
            ),
            stub(
                "getPointInto",
                vec![("key", "string"), ("dest", "Point")],
                Stmt::Return(crate::ast::Expr::Number(0.0)),
            ),
            stub(
                "getInt",
                vec![("key", "string")],
                Stmt::Return(crate::ast::Expr::Int(0)),
            ),
        ],
    }
}

pub fn synthetic_list_class() -> ClassDecl {
    let stub = |name: &str, params: Vec<(&str, &str)>, ret_stmt: Stmt| MethodDecl {
        is_async: false,
        flow: false,
        span: None,
        name: name.to_string(),
        type_params: vec![],
        decorators: vec![],
        params: params
            .into_iter()
            .map(|(n, ty)| MethodParam {
                name: n.to_string(),
                type_name: ty.to_string(),
                is_variadic: false,
            })
            .collect(),
        return_type_name: None,
        body: Block {
            spans: vec![],
            stmts: vec![ret_stmt],
        },
    };
    ClassDecl {
        source: None,
        kind: DeclKind::Class,
        name: LIST_BUILTIN.to_string(),
        type_params: vec![],
        decorators: vec![],
        instance_fields: vec![],
        ctor_params: vec![],
        methods: vec![
            stub("length", vec![], Stmt::Return(crate::ast::Expr::Int(0))),
            stub(
                "getString",
                vec![("index", "int")],
                Stmt::Return(crate::ast::Expr::String(String::new())),
            ),
            stub(
                "getInt",
                vec![("index", "int")],
                Stmt::Return(crate::ast::Expr::Int(0)),
            ),
        ],
    }
}

/// 組み込み Postgres 接続（`PgConnection.open` とインスタンスメソッドは codegen / ランタイム）。
pub fn synthetic_pg_connection_class() -> ClassDecl {
    let stub = |name: &str, params: Vec<(&str, &str)>, ret_stmt: Stmt| MethodDecl {
        is_async: false,
        flow: false,
        span: None,
        name: name.to_string(),
        type_params: vec![],
        decorators: vec![],
        params: params
            .into_iter()
            .map(|(n, ty)| MethodParam {
                name: n.to_string(),
                type_name: ty.to_string(),
                is_variadic: false,
            })
            .collect(),
        return_type_name: None,
        body: Block {
            spans: vec![],
            stmts: vec![ret_stmt],
        },
    };
    ClassDecl {
        source: None,
        kind: DeclKind::Class,
        name: PG_CONNECTION_BUILTIN.to_string(),
        type_params: vec![],
        decorators: vec![],
        instance_fields: vec![],
        ctor_params: vec![],
        methods: vec![
            stub(
                "scalar",
                vec![("sql", "string")],
                Stmt::Return(crate::ast::Expr::Number(-1.0)),
            ),
            stub("close", vec![], Stmt::Return(crate::ast::Expr::Number(0.0))),
        ],
    }
}
