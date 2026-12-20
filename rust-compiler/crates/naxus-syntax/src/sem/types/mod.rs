//! 式・メソッドの値型（プリミティブ: `double` / `int` / `boolean` / `string`）。

mod arguments;
mod assignability;
mod binary;
mod builtins;
mod call;
mod collections;
mod construct;
mod expression;
mod ffi;
mod fields;
mod http;
mod method_call;
mod resolve;
mod returns;

pub(super) use arguments::method_argument;
#[cfg(feature = "editor")]
use arguments::method_param_set;
pub use arguments::{check_method_call_args, method_param_types};
pub use assignability::{method_arg_assignable, val_types_assignable};
pub(crate) use collections::{list_element_type_name, map_value_type_name};
pub(crate) use expression::infer_expr;
pub(super) use expression::infer_receiver;
pub(super) use ffi::native_handle;
pub use ffi::{extern_param_types, extern_return_type};
pub(super) use fields::register_error;
pub(crate) use fields::{is_private_double, private_field_type};
pub use fields::{nullable_inner, struct_field_decl_type};
pub(crate) use resolve::split_angle_type;
pub use resolve::{json_list_element, resolve_type_ref, view_field_type};
#[cfg(feature = "editor")]
use returns::return_type_from_stmt;
pub use returns::{
    entry_run_return_type, infer_method_return, method_decl_return_type, method_return_type,
};

use std::collections::HashMap;

use crate::ast::{
    Block, ClassDecl, DeclKind, Expr, MethodDecl, MethodParam, Stmt, StructDecl, StructField,
    TypeRef,
};
use crate::di::ResolvedDi;
use crate::diagnostic::Diagnostic;
use crate::sem::builtin::{MAP_BUILTIN, PG_CONNECTION_BUILTIN};

pub const LIST_BUILTIN: &str = "List";

pub const PRIMITIVE_DOUBLE: &str = "double";
pub const PRIMITIVE_INT: &str = "int";
pub const PRIMITIVE_BOOLEAN: &str = "boolean";
pub const PRIMITIVE_STRING: &str = "string";
/// FFI・`this` 受け渡し用の不透明ポインタ（LLVM `ptr`）。
pub const PRIMITIVE_NATIVE: &str = "native";
pub const PRIMITIVE_VOID: &str = "void";

pub const HTTP_SERVE_METHOD: &str = "serve";
pub const HTTP_PARSE_QUERY_METHOD: &str = "parseQuery";
pub const HTTP_GET_METHOD: &str = "get";
pub const HTTP_HANDLE_METHOD: &str = "handle";
pub const HTTP_REQUEST_STRUCT: &str = "HttpRequest";
pub const HTTP_RESPONSE_STRUCT: &str = "HttpResponse";

const KV_BUILTIN: &str = "Kv";

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ValType {
    View(String),
    Ref(Box<ValType>),
    MutRef(Box<ValType>),
    Ptr(Box<ValType>),
    /// Opaque, borrowed payload of a thrown struct.
    Error,
    /// Payload-free enum. Enums with payloads use the owned aggregate ABI.
    Tag(String),
    Double,
    Int,
    Number(crate::Numeric),
    Array {
        element: super::array::ArrayElement,
        len: u32,
    },
    Slice(super::array::ArrayElement),
    Decimal,
    Bool,
    String,
    Native,
    NativeHandle(String),
    CStr,
    CBytes,
    CStrArray,
    Struct(String),
    /// 組み込み `Map<K,V>` instance（`new Map<K,V> { … }`）。
    MapInstance {
        key_type: String,
        value_type: String,
    },
    /// 組み込み `List<T>`（JSON デコード・将来の式用）。
    ListInstance {
        /// codegen 用の合成 / 名前付き struct 名。
        element_type: String,
        /// 推論時の匿名行型（例: `{ id: int, name: string }`）。注釈 `List<UserRow>` では `None`。
        anon_element: Option<Box<ValType>>,
    },
    /// 匿名 struct 型（`{ id: int, name: string }`）。`select` 投影の推論専用。
    AnonStruct(Vec<(String, ValType)>),
    /// 組み込み `PgConnection.open` の戻り（不透明ハンドル、`ptr`）。
    PgConnectionInstance,
    /// `field?: T`（`T` はプリミティブ）。値が無い状態を `null` で表す。
    Nullable(Box<ValType>),
    /// DI 注入クラスのインスタンス（ランタイムは `ptr` / `native` と同じ）。
    ClassInstance(String),
    /// `new` で生成した object（ヒープ上の値への `ptr`。所有者は 1 つ）。
    Object(String),
    /// メソッド戻り `void`（lifecycle 等）。
    Void,
}

/// 診断用の型表示（匿名 struct を `{ id: int, … }` 形式で出す）。
pub fn format_val_type(ty: &ValType) -> String {
    match ty {
        ValType::View(n) => n.clone(),
        ValType::Ref(t) => format!("Ref<{}>", format_val_type(t)),
        ValType::MutRef(t) => format!("MutRef<{}>", format_val_type(t)),
        ValType::Ptr(t) => format!("Ptr<{}>", format_val_type(t)),
        ValType::CStr => "CStr".into(),
        ValType::CBytes => "CBytes".into(),
        ValType::CStrArray => "CStrArray".into(),
        ValType::NativeHandle(tag) => format!("NativeHandle<{tag}>"),
        ValType::Array { element, len } => format!("Array<{}, {len}>", element.name()),
        ValType::Slice(element) => format!("Slice<{}>", element.name()),
        ValType::ListInstance {
            anon_element: Some(inner),
            ..
        } => format!("List<{}>", format_val_type(inner)),
        ValType::ListInstance { element_type, .. } => format!("List<{element_type}>"),
        ValType::MapInstance {
            key_type,
            value_type,
        } => format!("Map<{key_type}, {value_type}>"),
        ValType::AnonStruct(fields) => format!(
            "{{ {} }}",
            fields
                .iter()
                .map(|(n, t)| format!("{n}: {}", format_val_type(t)))
                .collect::<Vec<_>>()
                .join(", ")
        ),
        ValType::Nullable(inner) => format!("{}?", format_val_type(inner)),
        ValType::Struct(name) | ValType::Tag(name) => name.clone(),
        ValType::ClassInstance(name) | ValType::Object(name) => name.clone(),
        ValType::Double => "double".to_string(),
        ValType::Int => "int".to_string(),
        ValType::Number(n) => n.name().into(),
        ValType::Bool => "boolean".to_string(),
        ValType::Decimal => "decimal".into(),
        ValType::String => "string".to_string(),
        other => format!("{other:?}"),
    }
}

pub(crate) fn primitive_name_to_val(name: &str) -> Option<ValType> {
    if let Some(n) = crate::Numeric::named(name) {
        return Some(n.ty());
    }
    match name {
        PRIMITIVE_BOOLEAN => Some(ValType::Bool),
        "decimal" => Some(ValType::Decimal),
        PRIMITIVE_STRING => Some(ValType::String),
        PRIMITIVE_NATIVE => Some(ValType::Native),
        PRIMITIVE_VOID => Some(ValType::Void),
        _ => None,
    }
}

pub fn is_primitive_type(name: &str) -> bool {
    crate::Numeric::named(name).is_some()
        || matches!(name, PRIMITIVE_BOOLEAN | PRIMITIVE_STRING | "decimal")
}

pub fn is_condition_type(ty: &ValType) -> bool {
    matches!(
        ty,
        ValType::Double | ValType::Int | ValType::Number(_) | ValType::Bool
    )
}

pub(crate) struct MethodTypes<'a> {
    pub(super) uses: Option<&'a mut super::specialize::Uses>,
    pub(super) calls: Option<&'a mut super::overload::ResolvedCalls>,
    pub(super) extents: &'a super::array::Extents,
    pub(crate) class: &'a ClassDecl,
    pub(crate) di: &'a ResolvedDi,
    /// `select` 投影用合成 struct（check 終了時に `di.structs` へマージ）。
    pub(crate) extra_structs: &'a mut HashMap<String, StructDecl>,
    pub(crate) params: HashMap<String, ValType>,
    pub(crate) locals: HashMap<String, ValType>,
}

// Handle bindings share the lifetime of the local environment, but are never
// values. The ':' cannot occur in a source identifier. In particular no user
// class name or inferred local type can grant the authority to resolve.
pub(crate) fn scope_binding_key(binding: &str) -> String {
    format!(":scope:{binding}")
}

fn bound_scope<'a>(ctx: &'a MethodTypes<'_>, name: &str) -> Option<&'a str> {
    match ctx.locals.get(&scope_binding_key(name)) {
        Some(ValType::ClassInstance(scope)) => Some(scope),
        _ => None,
    }
}

fn err(where_at: &str, message: impl Into<String>) -> Diagnostic {
    Diagnostic::new(format!("{}: {}", where_at, message.into()))
}

fn span_diag(span: &Option<crate::ast::SourceSpan>, message: impl Into<String>) -> Diagnostic {
    let mut d = Diagnostic::new(message);
    if let Some(s) = span {
        d = d.at(*s);
    }
    d
}

/// Reuse the compiler's binding rules for editor queries, including inferred
/// struct and method results. An incomplete binding must not hide earlier ones.
#[cfg(feature = "editor")]
pub(crate) fn editor_locals(
    di: &ResolvedDi,
    class: &ClassDecl,
    method: &MethodDecl,
    active: &[&Stmt],
) -> HashMap<String, String> {
    let mut ctx = MethodTypes {
        uses: None,
        calls: None,
        extents: &Default::default(),
        class,
        di,
        extra_structs: &mut HashMap::new(),
        params: method_param_set(di, method).unwrap_or_default(),
        locals: HashMap::new(),
    };
    for stmt in active {
        if matches!(stmt, Stmt::Let { .. }) {
            let _ = return_type_from_stmt(&mut ctx, stmt, "editor");
        }
    }
    ctx.locals
        .into_iter()
        .map(|(k, v)| (k, format_val_type(&v)))
        .collect()
}
