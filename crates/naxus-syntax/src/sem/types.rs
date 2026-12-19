//! 式・メソッドの値型（プリミティブ: `double` / `int` / `boolean` / `string`）。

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

pub fn view_field_type(di: &ResolvedDi, f: &StructField) -> Result<ValType, Diagnostic> {
    let t = resolve_type_ref(
        di,
        &TypeRef {
            name: f.type_name.clone(),
            type_args: f.type_args.clone(),
        },
    )?;
    if f.nullable
        || !matches!(
            t,
            ValType::Ref(_)
                | ValType::Slice(_)
                | ValType::Bool
                | ValType::Int
                | ValType::Number(_)
                | ValType::Double
        )
    {
        return Err(Diagnostic::new(
            "view には Ref・Slice・数値・boolean だけを保持できます",
        ));
    }
    Ok(t)
}
fn resolve_named_type(di: &ResolvedDi, type_name: &str) -> Result<ValType, Diagnostic> {
    if di.views.contains_key(type_name) {
        return Ok(ValType::View(type_name.into()));
    }
    if let Some(v) = primitive_name_to_val(type_name) {
        if v != ValType::Native {
            return Ok(v);
        }
    }
    if di
        .structs
        .get(type_name)
        .is_some_and(|s| s.type_params.is_empty())
    {
        return Ok(super::enums::named(di, type_name));
    }
    if crate::sem::object::runtime_object(di, type_name).is_some() {
        return Ok(ValType::Object(type_name.to_string()));
    }
    Err(Diagnostic::new(format!("未知の型です: {type_name}")))
}

fn resolve_method_return_type(di: &ResolvedDi, type_name: &str) -> Result<ValType, Diagnostic> {
    if let Some((name, type_args)) = split_angle_type(type_name) {
        return resolve_type_ref(di, &TypeRef { name, type_args });
    }
    if di.views.contains_key(type_name) {
        return Err(Diagnostic::new(
            "view は返却できません。所有する struct を返してください",
        ));
    }
    let base = type_name.to_owned();
    if let Some(v) = primitive_name_to_val(&base) {
        return Ok(v);
    }
    if di
        .structs
        .get(&base)
        .is_some_and(|s| s.type_params.is_empty())
    {
        return Ok(super::enums::named(di, &base));
    }
    if crate::sem::object::runtime_object(di, &base).is_some() {
        return Ok(ValType::Object(base));
    }
    if di.classes.contains_key(&base) {
        return Ok(ValType::ClassInstance(base));
    }
    Err(Diagnostic::new(format!(
        "メソッド戻り型が不正です: {type_name}"
    )))
}

/// FFI の native は不透明ハンドル。LLVM 上で同じ ptr でもクラスとは互換でない。
pub fn method_arg_assignable(expected: &ValType, got: &ValType) -> bool {
    expected == got
}

/// `let x: List<UserRow> = …` の注釈型。
pub fn resolve_type_ref(di: &ResolvedDi, tr: &TypeRef) -> Result<ValType, Diagnostic> {
    match tr.name.as_str() {
        "Ref" | "MutRef" | "Ptr" => {
            let [arg] = tr.type_args.as_slice() else {
                return Err(Diagnostic::new("参照には型引数が1個必要です"));
            };
            if tr.name == "Ptr" && arg == "void" {
                return Ok(ValType::Ptr(Box::new(ValType::Void)));
            }
            let inner = resolve_method_param_type(di, arg)?;
            super::references::reference(&tr.name, inner)
        }
        "Array" | "Slice" => super::array::sequence_type(&tr.name, &tr.type_args),
        LIST_BUILTIN | MAP_BUILTIN => resolve_field_inner(
            &StructField {
                name: String::new(),
                nullable: false,
                type_name: tr.name.clone(),
                type_args: tr.type_args.clone(),
            },
            di,
            None,
        ),
        _ if !tr.type_args.is_empty() => {
            let decl = di
                .structs
                .get(&tr.name)
                .ok_or_else(|| Diagnostic::new(format!("未知の型 {}", tr.name)))?;
            let name = super::generics::ensure_monomorph_in_map(
                &mut HashMap::new(),
                &di.structs,
                decl,
                &tr.type_args,
            )?;
            Ok(ValType::Struct(name))
        }
        _ => resolve_named_type(di, &tr.name),
    }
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

/// `let` 注釈と推論結果の互換（`List<UserRow>` ≒ `List<{ id: int, … }>`）。
pub fn val_types_assignable(di: &ResolvedDi, expected: &ValType, got: &ValType) -> bool {
    if expected == got {
        return true;
    }
    match (expected, got) {
        (
            ValType::ListInstance {
                element_type: exp_elem,
                anon_element: None,
            },
            ValType::ListInstance {
                anon_element: Some(anon),
                ..
            },
        ) => anon_struct_matches_named(di, anon, exp_elem),
        _ => false,
    }
}

fn anon_struct_matches_named(di: &ResolvedDi, anon: &ValType, struct_name: &str) -> bool {
    let ValType::AnonStruct(anon_fields) = anon else {
        return false;
    };
    let Some(decl) = di.structs.get(struct_name) else {
        return false;
    };
    if decl.fields.len() != anon_fields.len() {
        return false;
    }
    for (sf, (an, aty)) in decl.fields.iter().zip(anon_fields.iter()) {
        if sf.name != *an {
            return false;
        }
        let expected_ty = struct_field_decl_type(sf, di);
        let Ok(expected_ty) = expected_ty else {
            return false;
        };
        if &expected_ty != aty {
            return false;
        }
    }
    true
}

fn resolve_field_inner(
    field: &StructField,
    di: &ResolvedDi,
    extra: Option<&HashMap<String, StructDecl>>,
) -> Result<ValType, Diagnostic> {
    match field.type_name.as_str() {
        name if di.views.contains_key(name) => {
            Err(Diagnostic::new("view を所有フィールドに保持できません"))
        }
        "Slice" => Err(Diagnostic::new(
            "借用した Slice をフィールドに保持できません",
        )),
        "Array" if field.nullable => Err(Diagnostic::new("nullable Array フィールドは未対応です")),
        "Array" => super::array::sequence_type("Array", &field.type_args),
        LIST_BUILTIN => {
            if field.type_args.len() != 1 {
                return Err(Diagnostic::new(
                    "List フィールドは型引数 1 個です（例: List<string>）".to_string(),
                ));
            }
            let elem = &field.type_args[0];
            if !json_collection_element_allowed(di, elem)
                && !extra.is_some_and(|x| x.contains_key(elem))
            {
                return Err(Diagnostic::new(format!(
                    "List の要素型 {elem} はプリミティブまたは具体的な struct を指定してください"
                )));
            }
            Ok(ValType::ListInstance {
                element_type: elem.clone(),
                anon_element: None,
            })
        }
        MAP_BUILTIN => {
            if field.type_args.len() != 2 {
                return Err(Diagnostic::new(
                    "Map フィールドは型引数 2 個です（例: Map<string, string>）".to_string(),
                ));
            }
            if field.type_args[0] != PRIMITIVE_STRING {
                return Err(Diagnostic::new(
                    "Map のキー型は string のみです（JSON オブジェクトのキーは string）"
                        .to_string(),
                ));
            }
            let vt = &field.type_args[1];
            if !json_collection_element_allowed(di, vt)
                && !extra.is_some_and(|x| x.contains_key(vt))
            {
                return Err(Diagnostic::new(format!(
                    "Map の値型 `{vt}` は未対応です（プリミティブまたは struct）"
                )));
            }
            Ok(ValType::MapInstance {
                key_type: PRIMITIVE_STRING.to_string(),
                value_type: vt.clone(),
            })
        }
        name if crate::sem::object::runtime_object(di, name).is_some() => Err(Diagnostic::new(
            format!("struct のフィールドに object `{name}` は持てません（struct はデータのみ）"),
        )),
        _ => resolve_named_type(di, &field.type_name),
    }
}

fn json_collection_element_allowed(di: &ResolvedDi, name: &str) -> bool {
    if di.structs.get(name).is_some_and(StructDecl::is_enum) {
        return false;
    }
    is_primitive_type(name)
        || di
            .structs
            .get(name)
            .is_some_and(|s| s.type_params.is_empty())
}

pub fn struct_field_decl_type(field: &StructField, di: &ResolvedDi) -> Result<ValType, Diagnostic> {
    if field.nullable
        && di
            .structs
            .get(&field.type_name)
            .is_some_and(StructDecl::is_enum)
    {
        return Err(Diagnostic::new("nullable enum は未対応です"));
    }
    let inner = resolve_field_inner(field, di, None)?;
    if field.nullable {
        Ok(ValType::Nullable(Box::new(inner)))
    } else {
        Ok(inner)
    }
}

pub fn nullable_inner<'a>(ty: &'a ValType) -> Option<&'a ValType> {
    match ty {
        ValType::Nullable(inner) => Some(inner.as_ref()),
        _ => None,
    }
}

fn struct_field_val_type_in_ctx(
    ctx: &MethodTypes<'_>,
    struct_name: &str,
    field: &str,
) -> Result<ValType, Diagnostic> {
    let st = lookup_struct_decl(ctx, struct_name)
        .ok_or_else(|| Diagnostic::new(format!("struct が見つかりません: {struct_name}")))?;
    if let Some(f) = st.fields.iter().find(|f| f.name == field) {
        return field_type_in_ctx(ctx, f);
    }
    Err(Diagnostic::new(format!(
        "struct {struct_name} にフィールド {field} がありません"
    )))
}

// Nested specializations can be referenced before the current method's
// inferred declarations are merged into the shared struct map.
fn field_type_in_ctx(ctx: &MethodTypes<'_>, field: &StructField) -> Result<ValType, Diagnostic> {
    if ctx.extra_structs.contains_key(&field.type_name) {
        let ty = ValType::Struct(field.type_name.clone());
        return Ok(if field.nullable {
            ValType::Nullable(Box::new(ty))
        } else {
            ty
        });
    }
    let inner = resolve_field_inner(field, ctx.di, Some(ctx.extra_structs))?;
    Ok(if field.nullable {
        ValType::Nullable(Box::new(inner))
    } else {
        inner
    })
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

pub fn extern_return_type(
    di: &ResolvedDi,
    func: &crate::ast::FunctionAst,
) -> Result<ValType, Diagnostic> {
    if func.c_abi {
        return super::ffi::result(di, func);
    }
    if let Some((base, args)) = split_angle_type(&func.return_type_name) {
        if base == "Array" && matches!(args.as_slice(),[item,_] if item=="u8") {
            return super::array::sequence_type(&base, &args);
        }
    }
    resolve_ffi_type(di, &func.return_type_name)
}

pub fn extern_param_types(
    di: &ResolvedDi,
    func: &crate::ast::FunctionAst,
) -> Result<HashMap<String, ValType>, Diagnostic> {
    let mut m = HashMap::new();
    for p in &func.params {
        let ty = if func.c_abi {
            super::ffi::parameter(di, &p.type_name)?
        } else if p.type_name == "Slice<u8>" {
            super::array::sequence_type("Slice", &["u8".into()])?
        } else {
            resolve_ffi_type(di, &p.type_name)?
        };
        if p.is_variadic || ty == ValType::Void || m.insert(p.name.clone(), ty).is_some() {
            return Err(Diagnostic::new(format!(
                "extern の仮引数が不正です: {}",
                p.name
            )));
        }
    }
    Ok(m)
}

pub(super) fn native_handle(di: &ResolvedDi, args: &[String]) -> Result<ValType, Diagnostic> {
    if let [tag] = args {
        if di.native_releases.contains_key(tag) {
            return Ok(ValType::NativeHandle(tag.clone()));
        }
    }
    Err(Diagnostic::new(
        "NativeHandle<T> の T には extern type を 1 個指定してください",
    ))
}

fn resolve_ffi_type(di: &ResolvedDi, type_name: &str) -> Result<ValType, Diagnostic> {
    // The Naxus runtime ABI passes integer lists by borrow and returns
    // freshly owned lists, as in Task.readBytesAsync. C ABI rules are separate.
    if type_name == "List<int>" {
        return Ok(ValType::ListInstance {
            element_type: "int".into(),
            anon_element: None,
        });
    }
    if let Some((base, args)) = split_angle_type(type_name) {
        if base == "NativeHandle" {
            return native_handle(di, &args);
        }
    }
    if let Some(v) = primitive_name_to_val(type_name) {
        return Ok(v);
    }
    if di.structs.contains_key(type_name) {
        return Err(Diagnostic::new(
            "struct は @Repr と extern \"C\" で明示してください",
        ));
    }
    Err(Diagnostic::new(format!(
        "extern の未知の型です: {type_name}"
    )))
}

pub fn method_return_type(
    di: &ResolvedDi,
    class_name: &str,
    method: &str,
) -> Result<ValType, Diagnostic> {
    let class = di
        .classes
        .get(class_name)
        .ok_or_else(|| Diagnostic::new(format!("クラスが見つかりません: {class_name}")))?;
    let m = class
        .methods
        .iter()
        .find(|m| m.name == method)
        .ok_or_else(|| {
            Diagnostic::new(format!(
                "class {class_name} にメソッド {method} がありません"
            ))
        })?;
    method_decl_return_type(di, class, m)
}

/// Generated declarations need not be present in the source class's method list.
pub fn method_decl_return_type(
    di: &ResolvedDi,
    class: &ClassDecl,
    m: &MethodDecl,
) -> Result<ValType, Diagnostic> {
    infer_callee_return(di, class, m, &mut HashMap::new())
}

// Keep concrete struct applications discovered while inferring a later
// declaration available to the caller (e.g. unbox(makeBox())).
fn infer_callee_return(
    di: &ResolvedDi,
    class: &ClassDecl,
    m: &MethodDecl,
    extra_structs: &mut HashMap<String, StructDecl>,
) -> Result<ValType, Diagnostic> {
    let key = (class.name.clone(), m.name.clone());
    if let Some(plan) = di.ownership.methods.get(&key) {
        return Ok(plan.result.clone());
    }
    if let Some(rt) = &m.return_type_name {
        return resolve_method_return_type(di, rt);
    }
    // Only the current inference stack is active, never other LSP requests.
    thread_local! {static ACTIVE:std::cell::RefCell<std::collections::HashSet<(String,String)>>=Default::default();}
    if !ACTIVE.with(|a| a.borrow_mut().insert(key.clone())) {
        return Err(Diagnostic::new(format!(
            "再帰する {}.{} は戻り型を指定してください",
            class.name, m.name
        ))
        .located(class, m.span));
    }
    let result = infer_method_return_core(di, class, m, extra_structs, false);
    ACTIVE.with(|a| a.borrow_mut().remove(&key));
    result.map_err(|d| d.located(class, m.span))
}

pub fn entry_run_return_type(di: &mut ResolvedDi) -> Result<ValType, Diagnostic> {
    let ty = method_return_type(di, &di.entry_class, &di.entry_method)?;
    if !matches!(ty, ValType::Double | ValType::String) {
        return Err(Diagnostic::new(
            "App.run() の戻りは double または string である必要があります".to_string(),
        ));
    }
    Ok(ty)
}

pub fn infer_method_return(
    di: &mut ResolvedDi,
    class: &ClassDecl,
    method: &MethodDecl,
) -> Result<ValType, Diagnostic> {
    let mut extra_structs = HashMap::new();
    let ty = infer_method_return_core(di, class, method, &mut extra_structs, true)?;
    di.structs.extend(extra_structs);
    Ok(ty)
}

fn infer_method_return_core(
    di: &ResolvedDi,
    class: &ClassDecl,
    method: &MethodDecl,
    extra_structs: &mut HashMap<String, StructDecl>,
    check_runtime_result: bool,
) -> Result<ValType, Diagnostic> {
    let where_at = format!(
        "class {}.{}()",
        class.name,
        super::overload::source_name(&method.name)
    );
    let mut ctx = MethodTypes {
        uses: None,
        extents: &Default::default(),
        class,
        di,
        extra_structs,
        params: method_param_set(di, method)?,
        locals: HashMap::new(),
    };
    if let Some(rt) = &method.return_type_name {
        let declared = resolve_method_return_type(di, rt)?;
        if matches!(declared, ValType::Void) {
            if !super::object::block_returns(&method.body).is_empty() {
                return Err(Diagnostic::new(format!(
                    "{where_at}: void メソッドに return は書けません"
                )));
            }
            return finish_method_return_ty(ValType::Void, check_runtime_result, &where_at);
        }
        for (i, stmt) in method.body.stmts.iter().enumerate() {
            if let Some(got) = return_type_from_stmt(&mut ctx, stmt, &where_at)
                .map_err(|d| d.located(class, method.body.spans.get(i).copied()))?
            {
                if !val_types_assignable(di, &declared, &got) {
                    return Err(Diagnostic::new(format!(
                        "{where_at}: return の型 {got:?} は宣言 {declared:?} と一致しません"
                    )));
                }
            }
        }
        return finish_method_return_ty(declared, check_runtime_result, &where_at);
    }
    let mut found: Option<ValType> = None;
    for (i, stmt) in method.body.stmts.iter().enumerate() {
        if let Some(ty) = return_type_from_stmt(&mut ctx, stmt, &where_at)
            .map_err(|d| d.located(class, method.body.spans.get(i).copied()))?
        {
            match found {
                None => found = Some(ty),
                Some(ref prev) if prev == &ty => {}
                Some(prev) => {
                    return Err(Diagnostic::new(format!(
                        "{where_at}: return の型が一致しません（{prev:?} と {ty:?}）"
                    )));
                }
            }
        }
    }
    let ty = found.ok_or_else(|| {
        Diagnostic::new(format!(
            "{where_at}: return がないか、return の型を決定できません"
        ))
    })?;
    finish_method_return_ty(ty, check_runtime_result, &where_at)
}

fn finish_method_return_ty(
    ty: ValType,
    check_runtime_result: bool,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    if matches!(ty, ValType::View(_) | ValType::Ptr(_)) {
        return Err(Diagnostic::new("view・ポインタは返却できません"));
    }
    if matches!(ty, ValType::Slice(_)) {
        return Err(Diagnostic::new(format!(
            "{where_at}: 借用した Slice は返せません。Array を返してください"
        )));
    }
    if ty == ValType::PgConnectionInstance {
        return Err(Diagnostic::new("ローカル PgConnection は返せません"));
    }
    if ty == ValType::Error {
        return Err(Diagnostic::new(format!(
            "{where_at}: 借用した Error は返せません"
        )));
    }
    if matches!(&ty, ValType::Nullable(inner) if **inner != ValType::String) {
        return Err(Diagnostic::new(format!(
            "{where_at}: string 以外の nullable の戻り値は未対応です。null を判定してから返してください"
        )));
    }
    if check_runtime_result && matches!(ty, ValType::ClassInstance(_)) {
        return Err(Diagnostic::new(format!(
            "{where_at}: DI クラスは返せません"
        )));
    }
    Ok(ty)
}

pub(crate) struct MethodTypes<'a> {
    pub(super) uses: Option<&'a mut super::specialize::Uses>,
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

pub fn method_variadic_param<'a>(method: &'a MethodDecl) -> Option<&'a MethodParam> {
    method.params.iter().find(|p| p.is_variadic)
}

pub fn method_min_argc(method: &MethodDecl) -> usize {
    method.params.iter().filter(|p| !p.is_variadic).count()
}

pub fn validate_method_arg_count(method: &MethodDecl, argc: usize) -> Result<(), Diagnostic> {
    let fixed = method_min_argc(method);
    let variadic = method_variadic_param(method);
    if let Some(v) = variadic {
        let min = if method.params.len() == 1 && v.is_variadic {
            1
        } else {
            fixed
        };
        if argc < min {
            return Err(Diagnostic::new(format!(
                "引数の個数が足りません（{} 個以上、いま: {} 個）",
                min, argc
            )));
        }
        return Ok(());
    }
    if argc != method.params.len() {
        return Err(Diagnostic::new(format!(
            "引数の個数が合いません（期待 {} 個、いま: {} 個）",
            method.params.len(),
            argc
        )));
    }
    Ok(())
}

pub(super) fn method_argument(
    ctx: &mut MethodTypes<'_>,
    arg: &Expr,
    ty: &str,
    at: &str,
) -> Result<ValType, Diagnostic> {
    if ty.starts_with("NativeHandle<") {
        if !matches!(arg, Expr::Variable { .. }) {
            return Err(err(at, "NativeHandle の借用はローカル変数だけです"));
        }
        return infer_receiver(ctx, arg, at);
    }
    infer_expr(ctx, arg, at)
}

pub fn check_method_call_args(
    ctx: &mut MethodTypes<'_>,
    owner: &str,
    method: &MethodDecl,
    args: &[Expr],
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
    di: &ResolvedDi,
) -> Result<(), Diagnostic> {
    validate_method_arg_count(method, args.len())
        .map_err(|d| span_diag(span, format!("{owner}.{}: {}", method.name, d.message)))?;
    let param_tys = method_param_types(di, method)?;
    let fixed_params: Vec<&MethodParam> = method.params.iter().filter(|p| !p.is_variadic).collect();
    let var_param = method_variadic_param(method);
    for (i, arg) in args.iter().enumerate() {
        let p = if i < fixed_params.len() {
            fixed_params[i]
        } else {
            var_param
                .ok_or_else(|| Diagnostic::new("内部エラー: 残余仮引数がありません".to_string()))?
        };
        let at = method_argument(ctx, arg, &p.type_name, where_at)?;
        let expected = param_tys
            .get(&p.name)
            .cloned()
            .ok_or_else(|| Diagnostic::new("内部エラー: 仮引数型がありません".to_string()))?;
        if !method_arg_assignable(&expected, &at) {
            return Err(span_diag(
                span,
                format!(
                    "引数 `{}` の型が合いません（期待 {expected:?}、いま {at:?}）",
                    p.name
                ),
            ));
        }
    }
    Ok(())
}

pub fn method_param_types(
    di: &ResolvedDi,
    method: &MethodDecl,
) -> Result<HashMap<String, ValType>, Diagnostic> {
    let mut m = HashMap::new();
    for p in &method.params {
        let ty = if p.type_name == "Error" {
            ValType::Error
        } else {
            resolve_method_param_type(di, &p.type_name)?
        };
        m.insert(p.name.clone(), ty);
    }
    Ok(m)
}

/// `List<Row>` の要素 struct 名。それ以外は `None`。
pub fn json_list_element(type_arg: &str) -> Option<String> {
    let (base, args) = split_angle_type(type_arg)?;
    if base == "List" && args.len() == 1 {
        args.into_iter().next()
    } else {
        None
    }
}

pub(crate) fn split_angle_type(type_name: &str) -> Option<(String, Vec<String>)> {
    let (base, inner) = type_name.trim().strip_suffix('>')?.split_once('<')?;
    let mut depth = 0usize;
    let mut quoted = false;
    let mut escaped = false;
    let mut args = Vec::new();
    let mut start = 0;
    for (i, ch) in inner.char_indices() {
        if escaped {
            escaped = false;
        } else if quoted {
            escaped = ch == '\\';
            quoted = ch != '"';
        } else {
            match ch {
                '"' => quoted = true,
                '<' => depth += 1,
                '>' => depth = depth.checked_sub(1)?,
                ',' if depth == 0 => {
                    args.push(inner[start..i].trim().to_owned());
                    start = i + 1;
                }
                _ => {}
            }
        }
    }
    args.push(inner[start..].trim().to_owned());
    if depth != 0 || quoted || base.trim().is_empty() || args.iter().any(String::is_empty) {
        return None;
    }
    Some((base.trim().to_owned(), args))
}

fn resolve_method_param_type(di: &ResolvedDi, type_name: &str) -> Result<ValType, Diagnostic> {
    if let Some((name, args)) = split_angle_type(type_name)
        && name == "NativeHandle"
    {
        return native_handle(di, &args);
    }
    if let Some((name, type_args)) = split_angle_type(type_name) {
        return resolve_type_ref(di, &TypeRef { name, type_args });
    }
    let nullable = type_name.ends_with('?') && !type_name.ends_with("?>");
    let base = if nullable {
        &type_name[..type_name.len().wrapping_sub(1)]
    } else {
        type_name
    };
    if nullable && di.views.contains_key(base) {
        return Err(Diagnostic::new("nullable view は使用できません"));
    }
    if nullable && di.structs.get(base).is_some_and(StructDecl::is_enum) {
        return Err(Diagnostic::new("nullable enum は未対応です"));
    }
    if base == PG_CONNECTION_BUILTIN {
        let inner = ValType::PgConnectionInstance;
        return if nullable {
            Ok(ValType::Nullable(Box::new(inner)))
        } else {
            Ok(inner)
        };
    }
    let inner = if let Some(v) = primitive_name_to_val(base) {
        v
    } else {
        resolve_named_type(di, base)?
    };
    if matches!(inner, ValType::Object(_)) {
        if nullable {
            return Err(Diagnostic::new(format!(
                "メソッド仮引数の nullable object `{base}` は未対応です"
            )));
        }
        return Ok(inner);
    }
    if di.classes.contains_key(base) {
        return Err(Diagnostic::new(format!(
            "メソッド仮引数にクラス型 `{base}` は使えません（struct・プリミティブ・nullable・PgConnection のみ）"
        )));
    }
    if nullable {
        Ok(ValType::Nullable(Box::new(inner)))
    } else {
        Ok(inner)
    }
}

fn method_param_set(
    di: &ResolvedDi,
    method: &MethodDecl,
) -> Result<HashMap<String, ValType>, Diagnostic> {
    method_param_types(di, method)
}

fn return_type_from_stmt(
    ctx: &mut MethodTypes<'_>,
    stmt: &Stmt,
    where_at: &str,
) -> Result<Option<ValType>, Diagnostic> {
    match stmt {
        Stmt::Match { subject, arms } => {
            let subject_ty = infer_expr(ctx, subject, where_at)?;
            let bindings = super::enums::patterns(ctx.di, &subject_ty, arms)?;
            let mut result = None;
            for (arm, binding) in arms.iter().zip(bindings) {
                let saved = ctx.locals.clone();
                if let Some((name, ty)) = binding {
                    ctx.locals.insert(name, ty);
                }
                if let Some(ty) = return_types_from_block(ctx, &arm.body, where_at)? {
                    result =
                        Some(merge_return_ty(where_at, result, ty).map_err(|d| d.at(arm.span))?);
                }
                ctx.locals = saved;
            }
            Ok(result)
        }
        Stmt::Throw(_) => Ok(None),
        Stmt::Return(expr) => Ok(Some(infer_expr(ctx, expr, where_at)?)),
        Stmt::Let {
            name,
            type_ann,
            init,
        } => {
            let ty = if let Some(tr) = type_ann {
                let ann = resolve_type_ref(ctx.di, tr)?;
                if let Some(init) = init
                    && !(matches!(ann, ValType::Ptr(_)) && matches!(init, Expr::Null))
                {
                    let got = infer_expr(ctx, init, where_at)?;
                    if !val_types_assignable(ctx.di, &ann, &got) {
                        return Err(Diagnostic::new(format!(
                            "{where_at}: 型注釈 {} と式の型 {} が一致しません",
                            format_val_type(&ann),
                            format_val_type(&got)
                        )));
                    }
                }
                ann
            } else if let Some(init) = init {
                infer_expr(ctx, init, where_at)?
            } else {
                ValType::Double
            };
            ctx.locals.insert(name.clone(), ty);
            Ok(None)
        }
        Stmt::If {
            cond,
            then_branch,
            else_branch,
        } => {
            let narrowed =
                null_checked_local(cond).and_then(|name| match ctx.locals.get(&name).cloned() {
                    Some(ValType::Nullable(inner)) => Some((name, *inner)),
                    _ => None,
                });
            let mut found = return_types_from_block(ctx, then_branch, where_at)?;
            let then_returns =
                found.is_some() || matches!(then_branch.stmts.last(), Some(Stmt::Throw(_)));
            let saved = narrowed
                .as_ref()
                .and_then(|(name, _)| ctx.locals.get(name).cloned());
            if let Some((name, inner)) = &narrowed {
                ctx.locals.insert(name.clone(), inner.clone());
            }
            if let Some(eb) = else_branch {
                if let Some(ty) = return_types_from_block(ctx, eb, where_at)? {
                    found = Some(merge_return_ty(where_at, found, ty)?);
                }
            }
            if !then_returns {
                if let Some((name, _)) = narrowed {
                    if let Some(saved) = saved {
                        ctx.locals.insert(name, saved);
                    }
                }
            }
            Ok(found)
        }
        Stmt::Block(b) => return_types_from_block(ctx, b, where_at),
        Stmt::For { init, body, .. } => {
            if let Some(init) = init {
                return_type_from_stmt(ctx, init, where_at)?;
            }
            return_types_from_block(ctx, body, where_at)
        }
        // A callback cannot return from its enclosing method or declare a local in it.
        Stmt::WithScope { .. } | Stmt::SetField { .. } | Stmt::Expr(_) => Ok(None),
    }
}

fn merge_return_ty(
    where_at: &str,
    found: Option<ValType>,
    ty: ValType,
) -> Result<ValType, Diagnostic> {
    match found {
        None => Ok(ty),
        Some(prev) if prev == ty => Ok(prev),
        Some(prev) => Err(Diagnostic::new(format!(
            "{where_at}: return の型が一致しません（{prev:?} と {ty:?}）"
        ))),
    }
}

fn null_checked_local(cond: &Expr) -> Option<String> {
    let Expr::Binary { op, left, right } = cond else {
        return None;
    };
    if op != "==" {
        return None;
    }
    match (left.as_ref(), right.as_ref()) {
        (Expr::Variable { name, .. }, Expr::Null) | (Expr::Null, Expr::Variable { name, .. }) => {
            Some(name.clone())
        }
        _ => None,
    }
}

fn return_types_from_block(
    ctx: &mut MethodTypes<'_>,
    block: &Block,
    where_at: &str,
) -> Result<Option<ValType>, Diagnostic> {
    let mut found: Option<ValType> = None;
    for stmt in &block.stmts {
        if let Some(ty) = return_type_from_stmt(ctx, stmt, where_at)? {
            match found {
                None => found = Some(ty),
                Some(ref prev) if prev == &ty => {}
                Some(prev) => {
                    return Err(Diagnostic::new(format!(
                        "{where_at}: return の型が一致しません（{prev:?} と {ty:?}）"
                    )));
                }
            }
        }
    }
    Ok(found)
}

fn infer_anon_struct_lit(
    ctx: &mut MethodTypes<'_>,
    fields: &[(String, Expr)],
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    let mut out = Vec::with_capacity(fields.len());
    for (name, expr) in fields {
        let ty = infer_expr(ctx, expr, where_at)?;
        if matches!(
            ty,
            ValType::View(_) | ValType::Ref(_) | ValType::MutRef(_) | ValType::Slice(_)
        ) {
            return Err(err(where_at, "借用値は匿名 struct に保持できません"));
        }
        out.push((name.clone(), ty));
    }
    Ok(ValType::AnonStruct(out))
}

fn unfinished_generic_object(class: &ClassDecl) -> Option<String> {
    if class.kind != DeclKind::Object || class.type_params.is_empty() {
        return None;
    }
    let terminal = class.methods.iter().find(|method| {
        method.params.is_empty()
            && !matches!(method.body.stmts.last(), Some(Stmt::Return(Expr::This)))
            && method.body.stmts.iter().any(|stmt| match stmt {
                Stmt::Return(expr) | Stmt::Expr(expr) | Stmt::SetField { value: expr, .. } => {
                    folds_to_value(expr)
                }
                Stmt::Let {
                    init: Some(expr), ..
                } => folds_to_value(expr),
                _ => false,
            })
    });
    Some(match terminal {
        Some(method) => format!(
            "ジェネリック object は .{}() まで同じ式で完結させてください",
            method.name
        ),
        None => "ジェネリック object は同じ式でメソッドを呼んでください".to_string(),
    })
}

fn folds_to_value(expr: &Expr) -> bool {
    match expr {
        Expr::Binary { .. } | Expr::MethodCall { .. } | Expr::Call { .. } => true,
        Expr::Field { object, .. } => folds_to_value(object),
        _ => false,
    }
}

pub(crate) fn infer_expr(
    ctx: &mut MethodTypes<'_>,
    expr: &Expr,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    let ty = infer_receiver(ctx, expr, where_at)?;
    if matches!(ty, ValType::NativeHandle(_))
        && !matches!(expr,Expr::Call{callee,..} if ctx.di.extern_fns.get(callee).is_some_and(|f|f.c_abi))
    {
        return Err(err(
            where_at,
            "NativeHandle は object フィールドの直接初期化と extern 引数への借用だけに使えます",
        ));
    }
    if let ValType::ClassInstance(name) = &ty {
        if let Some(class) = ctx.di.classes.get(name) {
            if let Some(message) = unfinished_generic_object(class) {
                return Err(err(where_at, message));
            }
        }
    }
    Ok(ty)
}

pub(super) fn infer_receiver(
    ctx: &mut MethodTypes<'_>,
    expr: &Expr,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    match expr {
        Expr::Arrow { .. } => Err(err(
            where_at,
            "アロー関数は並行処理 API の引数に限定されます",
        )),
        Expr::Variant {
            name,
            variant,
            args,
            span,
        } => super::enums::construct(ctx, name, variant, args.as_deref(), where_at)
            .map_err(|d| if d.line.is_some() { d } else { d.at(*span) }),
        Expr::Number(_) => Ok(ValType::Double),
        Expr::Int(_) => Ok(ValType::Int),
        Expr::Bool(_) => Ok(ValType::Bool),
        Expr::Null => Err(err(
            where_at,
            "null リテラルは struct 初期化など期待型が決まる文脈でのみ使えます",
        )),
        Expr::String(_) => Ok(ValType::String),
        Expr::This => {
            if ctx
                .di
                .decorator_artifacts
                .class_scopes
                .contains_key(&ctx.class.name)
            {
                return Err(err(
                    where_at,
                    "スコープ所有の this は生の参照として渡せません",
                ));
            }
            if crate::sem::object::is_runtime_object(ctx.di, ctx.class) {
                return Ok(ValType::Object(ctx.class.name.clone()));
            }
            Ok(ValType::ClassInstance(ctx.class.name.clone()))
        }
        Expr::Variable { name, span } => {
            if bound_scope(ctx, name).is_some() {
                return Err(span_diag(
                    span,
                    format!("スコープ引数 `{name}` は resolve<T>() の受け手としてのみ使えます"),
                ));
            }
            if let Some(ty) = ctx.params.get(name) {
                return Ok(ty.clone());
            }
            if let Some(ty) = ctx.locals.get(name) {
                return Ok(ty.clone());
            }
            if ctx.di.imported_globals.contains_key(name) {
                return Err(span_diag(
                    span,
                    format!("コンパイル時定数 `{name}` を実行時の値として取り出せません"),
                ));
            }
            if name == MAP_BUILTIN {
                return Err(span_diag(
                    span,
                    "組み込み Map は `new Map<…> { … }` で作ってください（import 不要）",
                ));
            }
            Err(span_diag(
                span,
                format!("未定義の変数です: {name}（{where_at}）"),
            ))
        }
        Expr::Binary { op, left, right } => {
            if matches!(op.as_str(), "==" | "!=") {
                if matches!(right.as_ref(), Expr::Null) {
                    let lt = infer_expr(ctx, left, where_at)?;
                    if matches!(lt, ValType::Ptr(_))
                        || lt == ValType::Native
                        || nullable_inner(&lt).is_some()
                    {
                        return Ok(ValType::Bool);
                    }
                }
                if matches!(left.as_ref(), Expr::Null) {
                    let rt = infer_expr(ctx, right, where_at)?;
                    if matches!(rt, ValType::Ptr(_))
                        || rt == ValType::Native
                        || nullable_inner(&rt).is_some()
                    {
                        return Ok(ValType::Bool);
                    }
                }
            }
            let lt = infer_expr(ctx, left, where_at)?;
            let rt = infer_expr(ctx, right, where_at)?;
            if lt == ValType::Decimal && rt == lt {
                return match op.as_str() {
                    "==" | "!=" | "<" | ">" | "<=" | ">=" => Ok(ValType::Bool),
                    "+" | "-" | "*" => Ok(lt),
                    "/" => {
                        super::decimal::register_error(ctx)?;
                        Ok(lt)
                    }
                    _ => Err(err(where_at, "decimal で使える演算は四則演算と比較です")),
                };
            }
            if op == "+" && lt == ValType::String && rt == ValType::String {
                return Ok(ValType::String);
            }
            if matches!(op.as_str(), "==" | "!=") && lt == ValType::String && rt == ValType::String
            {
                return Ok(ValType::Double);
            }
            if matches!(lt, ValType::Tag(_)) || matches!(rt, ValType::Tag(_)) {
                if lt == rt && matches!(op.as_str(), "==" | "!=") {
                    return Ok(ValType::Bool);
                }
                return Err(err(
                    where_at,
                    "enum は同じ型の値どうしで == と != のみ使えます",
                ));
            }
            if lt == ValType::Bool && rt == ValType::Bool {
                if matches!(op.as_str(), "==" | "!=") {
                    return Ok(ValType::Bool);
                }
                return Err(err(
                    where_at,
                    "boolean では == と != のみ使えます".to_string(),
                ));
            }
            if let (Some(a), Some(b)) = (lt.numeric(), rt.numeric()) {
                if matches!(op.as_str(), "<<" | ">>") && !a.float() && !b.float() {
                    if let Expr::Int(n) = right.as_ref() {
                        if !(0..a.bits() as i64).contains(n) {
                            return Err(err(
                                where_at,
                                format!("{} のシフト幅は 0 以上 {} 未満です", a.name(), a.bits()),
                            ));
                        }
                    }
                    return Ok(lt);
                }
                if a == b {
                    match op.as_str() {
                        "==" | "!=" | "<" | ">" | "<=" | ">=" => {
                            return Ok(if lt == ValType::Double {
                                lt
                            } else {
                                ValType::Bool
                            });
                        }
                        "+" | "-" | "*" | "/" => return Ok(lt),
                        "&" | "|" | "^" | "%" if !a.float() => return Ok(lt),
                        _ => {
                            return Err(err(
                                where_at,
                                format!("{} では演算子 {op} は使えません", a.name()),
                            ));
                        }
                    }
                }
            }
            Err(err(
                where_at,
                format!(
                    "演算子 {op} は同型の数値 / boolean、または string の + / == / != で使えます"
                ),
            ))
        }
        Expr::Ternary {
            cond,
            then_expr,
            else_expr,
        } => {
            let ct = infer_expr(ctx, cond, where_at)?;
            if !is_condition_type(&ct) {
                return Err(err(
                    where_at,
                    "条件式には数値または boolean が必要です".to_string(),
                ));
            }
            let tt = infer_expr(ctx, then_expr, where_at)?;
            if matches!(tt, ValType::View(_) | ValType::Ref(_) | ValType::MutRef(_)) {
                return Err(err(where_at, "参照は条件式から取り出せません"));
            }
            let et = infer_expr(ctx, else_expr, where_at)?;
            if tt != et {
                return Err(err(where_at, "三項演算子の両分支の型が一致しません"));
            }
            Ok(tt)
        }
        Expr::Index { object, index } => infer_index(ctx, object, index, false, where_at),
        Expr::IndexAssign {
            object,
            index,
            value,
        } => {
            let expected = infer_index(ctx, object, index, true, where_at)?;
            let got = infer_expr(ctx, value, where_at)?;
            if got != expected {
                return Err(err(
                    where_at,
                    format!("添字への代入の型が一致しません（期待 {expected:?}、いま {got:?}）"),
                ));
            }
            Ok(ValType::Void)
        }
        Expr::Field { object, field } => {
            if matches!(object.as_ref(), Expr::This)
                && crate::sem::object::is_runtime_object(ctx.di, ctx.class)
            {
                return crate::sem::object::object_field_type(ctx.di, ctx.class, field)
                    .map_err(|d| err(where_at, d.message));
            }
            if matches!(object.as_ref(), Expr::This) {
                let ty_name = field_type(ctx.class, field)
                    .ok_or_else(|| err(where_at, format!("未知のフィールドです: {field}")))?;
                if private_field_type(ctx.class, field) == Some("int") {
                    return Ok(ValType::Int);
                }
                if is_private_double(ctx.class, field) {
                    return Ok(ValType::Double);
                }
                if let Some(tag) = super::ffi::slot(ty_name) {
                    return Ok(ValType::Nullable(Box::new(ValType::NativeHandle(
                        tag.into(),
                    ))));
                }
                if ty_name == PRIMITIVE_NATIVE {
                    return Ok(ValType::Native);
                }
                if is_primitive_type(ty_name) {
                    return Err(err(
                        where_at,
                        format!(
                            "this.{field} は値として使えません（メソッド呼び出しを使ってください）"
                        ),
                    ));
                }
                if ctx
                    .di
                    .decorator_artifacts
                    .class_scopes
                    .contains_key(ty_name)
                {
                    return Err(err(
                        where_at,
                        format!("スコープ所有の this.{field} は生の参照として渡せません"),
                    ));
                }
                return Ok(ValType::ClassInstance(ty_name.to_string()));
            }
            let ot = infer_expr(ctx, object, where_at)?;
            if let ValType::View(n) = &ot {
                let f = ctx.di.views[n]
                    .fields
                    .iter()
                    .find(|f| f.name == *field)
                    .ok_or_else(|| err(where_at, "view にフィールドがありません"))?;
                return view_field_type(ctx.di, f);
            }
            let via_ref = super::references::root(object).is_some_and(|n| {
                matches!(
                    ctx.locals.get(n).or_else(|| ctx.params.get(n)),
                    Some(ValType::Ref(_) | ValType::MutRef(_))
                )
            }) || matches!(ot, ValType::Ref(_) | ValType::MutRef(_));
            let ot = match ot {
                ValType::Ref(t) | ValType::MutRef(t) => *t,
                other => other,
            };
            if let ValType::ClassInstance(class_name) = ot {
                let nested = ctx.di.classes.get(&class_name).ok_or_else(|| {
                    err(where_at, format!("クラスが見つかりません: {class_name}"))
                })?;
                let ty_name = field_type(nested, field)
                    .ok_or_else(|| err(where_at, format!("未知のフィールドです: {field}")))?;
                if ty_name == PRIMITIVE_NATIVE || super::ffi::slot(ty_name).is_some() {
                    return Err(err(
                        where_at,
                        format!(
                            "{class_name}.{field} は private native です。所有クラスのメソッドを使ってください"
                        ),
                    ));
                }
                if is_primitive_type(ty_name) {
                    return Err(err(
                        where_at,
                        format!(
                            "{class_name}.{field} は値として使えません（メソッド呼び出しを使ってください）"
                        ),
                    ));
                }
                return Ok(ValType::ClassInstance(ty_name.to_string()));
            }
            if let ValType::Object(name) = ot {
                return Err(err(
                    where_at,
                    format!("{name}.{field} は private です。object のメソッドを使ってください"),
                ));
            }
            let ValType::Struct(struct_name) = ot else {
                return Err(err(
                    where_at,
                    "フィールドアクセスは struct 変数に対してのみできます（MVP）",
                ));
            };
            let t = struct_field_val_type_in_ctx(ctx, &struct_name, field)?;
            if via_ref
                && matches!(
                    t,
                    ValType::ListInstance { .. }
                        | ValType::MapInstance { .. }
                        | ValType::Nullable(_)
                )
            {
                return Err(err(
                    where_at,
                    "参照経由でコレクション・nullable は取り出せません",
                ));
            }
            Ok(t)
        }
        Expr::StructLit { type_name, .. } => Err(err(
            where_at,
            format!(
                "`{type_name} {{ … }}` は使えません。`new {type_name} {{ … }}` を使ってください"
            ),
        )),
        Expr::AnonStructLit { fields } => infer_anon_struct_lit(ctx, fields, where_at),
        Expr::New {
            type_name,
            type_args,
            entries,
            struct_fields,
            field_map,
            span,
            ..
        } => {
            if (matches!(type_name.as_str(), "List" | "Map")
                || super::object::runtime_object(ctx.di, type_name).is_some())
                && let Some(uses) = ctx.uses.as_deref_mut()
            {
                uses.allocation_errors = true;
            }
            if let Some(view) = ctx.di.views.get(type_name) {
                if !type_args.is_empty()
                    || !entries.is_empty()
                    || field_map.is_some()
                    || view.fields.len() != struct_fields.len()
                {
                    return Err(err(where_at, "view の全フィールドを指定してください"));
                }
                let mut seen = std::collections::HashSet::new();
                for (n, e) in struct_fields {
                    let f = view
                        .fields
                        .iter()
                        .find(|f| f.name == *n)
                        .ok_or_else(|| err(where_at, "未知の view フィールド"))?;
                    let t = view_field_type(ctx.di, f)?;
                    if !seen.insert(n) || infer_expr(ctx, e, where_at)? != t {
                        return Err(err(
                            where_at,
                            "view のフィールドが重複しているか型が一致しません",
                        ));
                    }
                    if matches!(t, ValType::Slice(_))
                        && !matches!(e, Expr::Variable { .. })
                        && !matches!(e,Expr::MethodCall{receiver,method,..} if method=="slice" && matches!(receiver.as_ref(),Expr::Variable{..}))
                    {
                        return Err(err(
                            where_at,
                            "view の Slice には名前のある参照元が必要です",
                        ));
                    }
                }
                return Ok(ValType::View(type_name.clone()));
            }
            if type_name == "Array" {
                if !struct_fields.is_empty() || field_map.is_some() || !entries.is_empty() {
                    return Err(err(
                        where_at,
                        "Array の初期値は配列リテラルで指定してください",
                    ));
                }
                return super::array::sequence_type(type_name, type_args);
            }
            if field_map.is_some() {
                return Err(span_diag(
                    span,
                    "mapFields は namespace の定数生成でのみ使えます",
                ));
            }
            if ctx.di.classes.get(type_name).is_some_and(|class| {
                class.kind == DeclKind::Object && !class.type_params.is_empty()
            }) {
                return Err(span_diag(
                    span,
                    format!("object {type_name}: 実行時のジェネリック object には未対応です"),
                ));
            }
            if type_name == LIST_BUILTIN {
                if !entries.is_empty() || !struct_fields.is_empty() {
                    return Err(span_diag(span, "List の初期化には {} を指定してください"));
                }
                resolve_type_ref(
                    ctx.di,
                    &TypeRef {
                        name: type_name.clone(),
                        type_args: type_args.clone(),
                    },
                )
            } else if type_name == MAP_BUILTIN {
                infer_new_map(
                    ctx,
                    type_name,
                    type_args,
                    entries,
                    struct_fields,
                    span,
                    where_at,
                )
            } else if crate::sem::object::runtime_object(ctx.di, type_name).is_some() {
                infer_new_object(
                    ctx,
                    type_name,
                    type_args,
                    entries,
                    struct_fields,
                    span,
                    where_at,
                )
            } else {
                infer_new_struct(
                    ctx,
                    type_name,
                    type_args,
                    entries,
                    struct_fields,
                    span,
                    where_at,
                )
            }
        }
        Expr::ArrayLit { elements } => super::array::literal(ctx, elements, where_at),
        Expr::MethodCall {
            receiver,
            method,
            type_args,
            args,
            span,
        } => {
            if let Expr::Variable { name, .. } = receiver.as_ref()
                && let Some(row) = bound_scope(ctx, name)
                    .and_then(|s| s.strip_prefix("#pool:"))
                    .map(str::to_owned)
            {
                if args.len() != 1 || !type_args.is_empty() {
                    return Err(span_diag(span, "Pool の操作には引数が 1 個必要です"));
                }
                let ty = infer_expr(ctx, &args[0], where_at)?;
                return match method.as_str() {
                    "insert" if ty == ValType::Struct(row.clone()) => Ok(ValType::Int),
                    "get" if ty == ValType::Int => Ok(ValType::Struct(row)),
                    "has" | "remove" if ty == ValType::Int => Ok(ValType::Bool),
                    _ => Err(span_diag(
                        span,
                        format!("Pool<{row}> の操作または引数の型が不正です"),
                    )),
                };
            }
            if matches!(receiver.as_ref(),Expr::Variable{name,..} if name=="#layout") {
                crate::layout::query(ctx.di, ctx.extra_structs, method, type_args, args)
                    .map_err(|e| span_diag(span, e))?;
                return Ok(ValType::Int);
            }
            let string_method = super::string::StringMethod::named(method);
            if (string_method.is_some() || method == "slice")
                && !matches!(receiver.as_ref(), Expr::This)
            {
                let ty = infer_receiver(ctx, receiver, where_at)?;
                let ty = match ty {
                    ValType::Ref(t) | ValType::MutRef(t) => *t,
                    other => other,
                };
                if matches!(ty, ValType::Array { .. } | ValType::Slice(_)) {
                    if !type_args.is_empty() {
                        return Err(span_diag(span, "配列操作に型引数は指定できません"));
                    }
                    return super::array::method(ctx, &ty, receiver, method, args, where_at);
                }
                if ty == ValType::String
                    && let Some(op) = string_method
                {
                    if !type_args.is_empty() {
                        return Err(span_diag(
                            span,
                            format!("string.{method} に型引数は指定できません"),
                        ));
                    }
                    return op.check(ctx, receiver, method, args, where_at).map_err(
                        |d| match span {
                            Some(s) if d.line.is_none() => d.at(*s),
                            _ => d,
                        },
                    );
                }
            }
            if matches!(method.as_str(), "round" | "divide")
                && !matches!(receiver.as_ref(), Expr::This)
                && infer_receiver(ctx, receiver, where_at)? == ValType::Decimal
            {
                if !type_args.is_empty() {
                    return Err(span_diag(span, "decimal の演算に型引数は指定できません"));
                }
                return super::decimal::method(ctx, method, args, where_at);
            }
            if method == "resolve"
                && !type_args.is_empty()
                && resolved_receiver(ctx, expr)?.is_some()
            {
                return Err(span_diag(
                    span,
                    "resolve<T>() の生の参照は値として使えません（直後にメソッドを呼んでください）",
                ));
            }
            if let Some(ty) = crate::sem::applied::try_infer(ctx, expr, where_at)? {
                return Ok(ty);
            }
            if let Expr::MethodCall { .. } = receiver.as_ref() {
                // Validate the complete generic chain with its literal name
                // binding before resolving any unbound receiver in isolation.
                if let Some(ty) =
                    crate::sem::const_query::try_infer_const_query_return(ctx, expr, where_at)?
                {
                    return Ok(ty);
                }
                let scoped = resolved_receiver(ctx, receiver)?;
                let recv_ty = match scoped {
                    Some(class) => ValType::ClassInstance(class.to_owned()),
                    None => infer_receiver(ctx, receiver, where_at)?,
                };
                if let Some(elem) = list_element_type_name(&recv_ty) {
                    return infer_list_instance_method(ctx, method, args, span, where_at, &elem);
                }
                if let Some(vt) = map_value_type_name(&recv_ty) {
                    return infer_map_instance_method(ctx, method, args, span, where_at, &vt);
                }
                if let ValType::Object(owner) = &recv_ty {
                    return crate::sem::object::infer_object_call(ctx, owner, expr, where_at);
                }
                let ValType::ClassInstance(recv_class) = recv_ty else {
                    return Err(span_diag(
                        span,
                        "メソッドチェインの受け手はクラスインスタンスである必要があります",
                    ));
                };
                let recv = ctx.di.classes.get(&recv_class).ok_or_else(|| {
                    err(where_at, format!("クラスが見つかりません: {recv_class}"))
                })?;
                if let Some(result) = super::specialize::call(ctx, recv, expr, where_at)? {
                    return Ok(result);
                }
                let m = super::overload::resolve_call(ctx, recv, method, args, span, where_at)?
                    .ok_or_else(|| {
                        span_diag(
                            span,
                            format!("class {recv_class} にメソッド {method} がありません"),
                        )
                    })?;
                if scoped.is_some() && !type_args.is_empty() {
                    return Err(span_diag(
                        span,
                        "resolve したインスタンスのメソッドに型引数は付けられません",
                    ));
                }

                let result = infer_callee_return(ctx.di, recv, m, ctx.extra_structs)?;
                if scoped.is_some() && matches!(result, ValType::ClassInstance(_) | ValType::Native)
                {
                    return Err(span_diag(
                        span,
                        "resolve したインスタンスのメソッドから生の参照を取り出せません",
                    ));
                }
                return Ok(result);
            }
            if let Expr::Variable { name, .. } = receiver.as_ref() {
                if bound_scope(ctx, name).is_some() {
                    return Err(span_diag(
                        span,
                        format!(
                            "スコープ引数 `{name}` は `{name}.resolve<T>().method(...)` の形でのみ使えます"
                        ),
                    ));
                }
            }
            if let Expr::Variable { name, .. } = receiver.as_ref() {
                if name == KV_BUILTIN {
                    return infer_kv_builtin(ctx, method, args, span, where_at);
                }
                if name == PG_CONNECTION_BUILTIN {
                    if method == "open" {
                        return infer_pg_connection_open(ctx, args, span, where_at);
                    }
                    return Err(span_diag(
                        span,
                        format!(
                            "PgConnection.{method} は未対応です。組み込みは PgConnection.open のみです（インスタンスは conn.scalar / conn.close）"
                        ),
                    ));
                }
                if name == "Json" && method == "encode" {
                    if args.len() != 1 || !type_args.is_empty() {
                        return Err(span_diag(span, "Json.encode(value) は引数 1 個です"));
                    }
                    let ty = infer_expr(ctx, &args[0], where_at)?;
                    let name = match &ty {
                        ValType::Struct(name)
                        | ValType::ListInstance {
                            element_type: name, ..
                        } => name,
                        _ => {
                            return Err(span_diag(
                                span,
                                "Json.encode には struct または List<struct> が必要です",
                            ));
                        }
                    };
                    let decl = ctx
                        .extra_structs
                        .get(name)
                        .or_else(|| ctx.di.structs.get(name));
                    if !decl.is_some_and(|s| {
                        !s.is_enum()
                            && s.fields.iter().all(|f| {
                                !f.nullable
                                    && matches!(
                                        f.type_name.as_str(),
                                        "int" | "double" | "boolean" | "string" | "decimal"
                                    )
                            })
                    }) {
                        return Err(span_diag(
                            span,
                            "Json.encode には非 nullable の int / double / decimal / boolean / string だけを持つ struct を指定してください",
                        ));
                    }
                    return Ok(ValType::String);
                }
                if name == "Json" && method == "decode" {
                    return infer_json_decode(ctx, type_args, args, span, where_at);
                }
                if name == "Json" && method == "peekDecodeOk" {
                    if !type_args.is_empty() || !args.is_empty() {
                        return Err(span_diag(
                            span,
                            "Json.peekDecodeOk() に引数や型引数は付けられません",
                        ));
                    }
                    return Ok(ValType::Bool);
                }
                if name == "Http" {
                    return infer_http_builtin(ctx, method, args, span, where_at);
                }
            }
            if let Expr::Variable { name, .. } = receiver.as_ref() {
                if let Some(ValType::Struct(_)) = ctx.locals.get(name) {
                    return Err(span_diag(
                        span,
                        format!("struct 変数 {name} にメソッドはありません（MVP）"),
                    ));
                }
                if name == "console" {
                    if method != "log" {
                        return Err(span_diag(
                            span,
                            format!(
                                "console.{method} は未対応です。組み込みは console.log(...) のみです（import 不要）"
                            ),
                        ));
                    }
                    if args.is_empty() {
                        return Err(span_diag(span, "console.log には引数が 1 個以上必要です"));
                    }
                    for arg in args {
                        match infer_expr(ctx, arg, where_at)? {
                            ValType::Double
                            | ValType::Int
                            | ValType::Number(_)
                            | ValType::String
                            | ValType::Decimal => {}
                            _ => {
                                return Err(span_diag(
                                    span,
                                    "console.log の引数は数値または string です",
                                ));
                            }
                        }
                    }
                    return Ok(ValType::Double);
                }
                if let Some(ValType::MapInstance { value_type, .. }) =
                    ctx.locals.get(name).or_else(|| ctx.params.get(name))
                {
                    let value_type = value_type.clone();
                    return infer_map_instance_method(
                        ctx,
                        method,
                        args,
                        span,
                        where_at,
                        &value_type,
                    );
                }
                if let Some(ValType::ListInstance { element_type, .. }) =
                    ctx.locals.get(name).or_else(|| ctx.params.get(name))
                {
                    let element_type = element_type.clone();
                    return infer_list_instance_method(
                        ctx,
                        method,
                        args,
                        span,
                        where_at,
                        &element_type,
                    );
                }
                if ctx.locals.get(name) == Some(&ValType::PgConnectionInstance)
                    || ctx.params.get(name) == Some(&ValType::PgConnectionInstance)
                {
                    return infer_pg_connection_instance_method(ctx, method, args, span, where_at);
                }
                if let Some(ValType::Object(owner)) =
                    ctx.locals.get(name).or_else(|| ctx.params.get(name))
                {
                    let owner = owner.clone();
                    return crate::sem::object::infer_object_call(ctx, &owner, expr, where_at);
                }
                return Err(err(where_at, format!("未定義の変数です: {name}")));
            }
            if let Expr::Field { object, field } = receiver.as_ref() {
                if !matches!(object.as_ref(), Expr::This | Expr::Variable { .. }) {
                    let ty = infer_expr(ctx, receiver, where_at)?;
                    if let Some(elem) = list_element_type_name(&ty) {
                        return infer_list_instance_method(
                            ctx, method, args, span, where_at, &elem,
                        );
                    }
                    if let Some(vt) = map_value_type_name(&ty) {
                        return infer_map_instance_method(ctx, method, args, span, where_at, &vt);
                    }
                }
                if let Expr::Variable { name, .. } = object.as_ref() {
                    let struct_ty = ctx.locals.get(name).or_else(|| ctx.params.get(name));
                    if let Some(ValType::Struct(struct_name)) = struct_ty {
                        let fty = struct_field_val_type_in_ctx(ctx, struct_name, field)
                            .map_err(|d| err(where_at, d.message))?;
                        if let Some(elem) = list_element_type_name(&fty) {
                            return infer_list_instance_method(
                                ctx, method, args, span, where_at, &elem,
                            );
                        }
                        if let Some(vt) = map_value_type_name(&fty) {
                            return infer_map_instance_method(
                                ctx, method, args, span, where_at, &vt,
                            );
                        }
                    }
                }
            }
            if let Expr::Field { object, field } = receiver.as_ref() {
                if matches!(object.as_ref(), Expr::This)
                    && crate::sem::object::is_runtime_object(ctx.di, ctx.class)
                {
                    let fty = crate::sem::object::object_field_type(ctx.di, ctx.class, field)
                        .map_err(|d| err(where_at, d.message))?;
                    if let Some(elem) = list_element_type_name(&fty) {
                        return infer_list_instance_method(
                            ctx, method, args, span, where_at, &elem,
                        );
                    }
                    if let Some(vt) = map_value_type_name(&fty) {
                        return infer_map_instance_method(ctx, method, args, span, where_at, &vt);
                    }
                    if let ValType::Object(owner) = fty {
                        return crate::sem::object::infer_object_call(ctx, &owner, expr, where_at);
                    }
                }
            }
            if !matches!(receiver.as_ref(), Expr::This | Expr::Field { .. }) {
                if let ValType::Object(owner) = infer_receiver(ctx, receiver, where_at)? {
                    return crate::sem::object::infer_object_call(ctx, &owner, expr, where_at);
                }
            }
            let (field_name, recv_class) = match receiver.as_ref() {
                Expr::This => (String::new(), ctx.class.name.clone()),
                Expr::Field { object, field } => {
                    if !matches!(object.as_ref(), Expr::This) {
                        return Err(err(
                            where_at,
                            "メソッド呼び出しは this.フィールド.method() を想定しています",
                        ));
                    }
                    let ty = field_type(ctx.class, field)
                        .ok_or_else(|| err(where_at, format!("未知のフィールドです: {field}")))?;
                    if is_primitive_type(ty) {
                        return Err(err(
                            where_at,
                            format!("this.{field} はクラス型ではないためメソッドを呼べません"),
                        ));
                    }
                    (field.clone(), ty.to_string())
                }
                _ => {
                    return Err(err(
                        where_at,
                        "メソッド呼び出しのレシーバが不正です（this または this.フィールド.method() を想定）",
                    ));
                }
            };
            let recv =
                ctx.di.classes.get(&recv_class).ok_or_else(|| {
                    err(where_at, format!("クラスが見つかりません: {recv_class}"))
                })?;
            if let Some(result) = super::specialize::call(ctx, recv, expr, where_at)? {
                return Ok(result);
            }
            let m = super::overload::resolve_call(ctx, recv, method, args, span, where_at)?
                .ok_or_else(|| {
                    let at = if field_name.is_empty() {
                        format!("this.{method}")
                    } else {
                        format!("this.{field_name}.{method}")
                    };
                    span_diag(
                        span,
                        format!("class {recv_class} にメソッド {method} がありません（{at}）"),
                    )
                })?;
            if crate::sem::applied::is_expression_factory(ctx.di, &recv_class, m) {
                let message = m
                    .return_type_name
                    .as_deref()
                    .and_then(|ty| split_angle_type(ty))
                    .and_then(|(base, _)| ctx.di.classes.get(&base))
                    .and_then(|class| unfinished_generic_object(class))
                    .unwrap_or_else(|| {
                        "ジェネリック object は同じ式でメソッドを呼んでください".to_string()
                    });
                return Err(span_diag(span, message));
            }

            infer_callee_return(ctx.di, recv, m, ctx.extra_structs)
        }
        Expr::Call { callee, args } if callee == "#guard:pick" => {
            let first = infer_expr(ctx, &args[1], where_at)?;
            if !matches!(
                first,
                ValType::Int
                    | ValType::Double
                    | ValType::Number(_)
                    | ValType::Bool
                    | ValType::Tag(_)
                    | ValType::String
                    | ValType::Decimal
                    | ValType::Struct(_)
                    | ValType::ListInstance { .. }
                    | ValType::MapInstance { .. }
                    | ValType::Object(_)
            ) {
                return Err(err(where_at, "race は所有可能な結果型を指定してください"));
            }
            for arg in &args[2..] {
                if infer_expr(ctx, arg, where_at)? != first {
                    return Err(err(where_at, "race の結果型が一致しません"));
                }
            }
            Ok(first)
        }
        Expr::Call { callee, .. } if callee.starts_with("#guard:") => {
            if let Some(uses) = ctx.uses.as_deref_mut() {
                uses.allocation_errors = true;
            }
            Ok(ValType::Void)
        }
        Expr::Call { callee, .. } if callee == "#rx:check" => Ok(ValType::Bool),
        Expr::Call { callee, args }
            if callee.starts_with("#rx:sample:") || callee.starts_with("#rx:borrow:") =>
        {
            let t = &callee["#rx:sample:".len()..];
            let (name, type_args) = split_angle_type(t).unwrap_or((t.to_owned(), vec![]));
            let expected = resolve_type_ref(ctx.di, &TypeRef { name, type_args })?;
            if let Some(value) = args.first() {
                if infer_expr(ctx, value, where_at)? != expected {
                    return Err(err(where_at, "Subject の通知型が一致しません"));
                }
                Ok(ValType::Void)
            } else {
                Ok(expected)
            }
        }
        Expr::Call { callee, args } if callee.starts_with("#rx:") => {
            let expected = match callee.rsplit(':').next() {
                Some("double") => ValType::Double,
                Some("string") => ValType::String,
                Some("boolean") => ValType::Bool,
                _ => ValType::Int,
            };
            for arg in args {
                if infer_expr(ctx, arg, where_at)? != expected {
                    return Err(err(where_at, "Subject の通知型が一致しません"));
                }
            }
            Ok(ValType::Void)
        }
        Expr::Call { callee, args } if callee.starts_with("#event:") => {
            if let Some(uses) = ctx.uses.as_deref_mut() {
                uses.allocation_errors = true;
            }
            let op = &callee[7..];
            for (i, arg) in args.iter().enumerate() {
                let want = if op == "27" && i == 3 {
                    ValType::ListInstance {
                        element_type: "int".into(),
                        anon_element: None,
                    }
                } else if i >= 3 {
                    ValType::String
                } else {
                    ValType::Int
                };
                if infer_expr(ctx, arg, where_at)? != want {
                    return Err(err(
                        where_at,
                        format!("非同期操作の引数 {} は {:?} が必要です", i + 1, want),
                    ));
                }
            }
            Ok(match op {
                "10" | "11" | "14" => ValType::Bool,
                "15" => ValType::String,
                "29" => ValType::ListInstance {
                    element_type: "int".into(),
                    anon_element: None,
                },
                "30" => ValType::Void,
                "9" | "12" | "16" | "17" | "18" | "19" => ValType::Void,
                _ => ValType::Int,
            })
        }
        Expr::Call { callee, .. }
            if callee == "#resume:load"
                || callee == "#resume:lane"
                || callee == "#resume:input" =>
        {
            Ok(ValType::Int)
        }
        Expr::Call { callee, .. } if callee.starts_with("#resume:") => Ok(ValType::Void),
        Expr::Call { callee, .. } if callee.starts_with("#parallel:") => {
            Ok(ctx.di.parallel[super::parallel::id(callee)].result.clone())
        }
        Expr::Call { callee, args } if super::references::operation(callee) => {
            super::references::infer(ctx, callee, args, where_at)
        }
        Expr::Call { callee, args, .. } => {
            if callee == "#decimal" {
                return Ok(ValType::Decimal);
            }
            if callee == "decimal" {
                let [arg] = args.as_slice() else {
                    return Err(err(
                        where_at,
                        "decimal は整数または十進文字列 1 個を受け取ります",
                    ));
                };
                let from = infer_expr(ctx, arg, where_at)?;
                if from == ValType::String {
                    super::decimal::register_error(ctx)?;
                } else if !from.numeric().is_some_and(|n| !n.float()) {
                    return Err(err(
                        where_at,
                        "decimal への変換には整数または十進文字列を使ってください",
                    ));
                }
                return Ok(ValType::Decimal);
            }
            let cast = crate::Numeric::named(callee);
            if cast.is_some() || matches!(callee.as_str(), "#not" | "#neg") {
                let [arg] = args.as_slice() else {
                    return Err(err(where_at, "数値変換には引数が 1 個必要です"));
                };
                let ty = infer_expr(ctx, arg, where_at)?;
                if callee == "#neg" && ty == ValType::Decimal {
                    return Ok(ty);
                }
                if matches!(callee.as_str(), "CInt" | "CUInt" | "CSize") {
                    if let Some(uses) = ctx.uses.as_deref_mut() {
                        uses.allocation_errors = true
                    }
                    if ty.numeric().is_some_and(|n| n.float()) {
                        return Err(err(where_at, "C 整数への変換には整数を指定してください"));
                    }
                }
                let n = ty
                    .numeric()
                    .ok_or_else(|| err(where_at, "数値型の引数が必要です"))?;
                if callee == "#not" && n.float() {
                    return Err(err(where_at, "~ は整数型にのみ使えます"));
                }
                return Ok(cast.unwrap_or(n).ty());
            }
            if bound_scope(ctx, callee).is_some() {
                return Err(err(
                    where_at,
                    format!("スコープ引数 `{callee}` は関数ではありません"),
                ));
            }
            infer_extern_call(ctx, callee, args, where_at)
        }
        Expr::Assign { name, value } => {
            if bound_scope(ctx, name).is_some() {
                return Err(err(
                    where_at,
                    format!("スコープ引数 `{name}` に代入できません"),
                ));
            }
            let vt = infer_expr(ctx, value, where_at)?;
            let local = ctx.locals.get(name).ok_or_else(|| {
                err(
                    where_at,
                    format!("代入先のローカル変数がありません: {name}"),
                )
            })?;
            if *local != vt {
                return Err(err(
                    where_at,
                    format!("変数 {name} への代入の型が一致しません"),
                ));
            }
            if matches!(local, ValType::Nullable(_)) {
                return Err(err(where_at, "nullable 変数への再代入には未対応です"));
            }
            Ok(vt)
        }
    }
}

/// Only this immediate receiver position consumes a resolve. No expression
/// type is ever assigned to the borrowed instance or to the callback handle.
fn resolved_receiver<'a>(
    ctx: &MethodTypes<'_>,
    expr: &'a Expr,
) -> Result<Option<&'a str>, Diagnostic> {
    let Expr::MethodCall {
        receiver,
        method,
        type_args,
        args,
        span,
    } = expr
    else {
        return Ok(None);
    };
    let Expr::Variable { name, .. } = receiver.as_ref() else {
        return Ok(None);
    };
    let Some(scope) = bound_scope(ctx, name) else {
        return Ok(None);
    };
    let [target] = type_args.as_slice() else {
        return Err(span_diag(
            span,
            "スコープ引数には resolve<T>() の型引数が 1 個必要です",
        ));
    };
    if method != "resolve" || !args.is_empty() {
        return Err(span_diag(
            span,
            "スコープ引数には引数なしの resolve<T>() のみ使えます",
        ));
    }
    if !ctx.di.classes.contains_key(target) {
        return Err(span_diag(
            span,
            format!("resolve<{target}>: class `{target}` が見つかりません"),
        ));
    }
    if ctx
        .di
        .decorator_artifacts
        .class_scopes
        .get(target)
        .map(String::as_str)
        != Some(scope)
    {
        return Err(span_diag(
            span,
            format!(
                "resolve<{target}>: @Scoped({scope}) の class のみ解決できます（親の依存はコンストラクタで注入してください）"
            ),
        ));
    }
    Ok(Some(target))
}

pub(crate) fn is_private_double(class: &ClassDecl, field: &str) -> bool {
    private_field_type(class, field) == Some(PRIMITIVE_DOUBLE)
}

pub(crate) fn private_field_type<'a>(class: &'a ClassDecl, field: &str) -> Option<&'a str> {
    let mut fields = class.instance_fields.iter().filter(|f| f.name == field);
    let first = fields.next()?;
    (fields.next().is_none() && !class.ctor_params.iter().any(|p| p.name == field))
        .then_some(first.type_name.as_str())
}

fn check_struct_literal(
    ctx: &mut MethodTypes<'_>,
    type_name: &str,
    fields: &[(String, Expr)],
    where_at: &str,
) -> Result<(), Diagnostic> {
    check_literal_fields(ctx, type_name, fields, where_at, HashMap::new())
}

// Inference has already visited the initializers of an implicit application.
// Reuse their types so nested constructors are not rechecked at every level.
fn check_literal_fields(
    ctx: &mut MethodTypes<'_>,
    type_name: &str,
    fields: &[(String, Expr)],
    where_at: &str,
    mut inferred: HashMap<String, ValType>,
) -> Result<(), Diagnostic> {
    let st = lookup_struct_decl(ctx, type_name)
        .ok_or_else(|| Diagnostic::new(format!("{where_at}: 未知の struct です: {type_name}")))?
        .clone();
    for decl in &st.fields {
        let Some((_, lit_expr)) = fields.iter().find(|(n, _)| n == &decl.name) else {
            if decl.nullable {
                continue;
            }
            return Err(Diagnostic::new(format!(
                "{where_at}: struct {type_name} のリテラルにフィールド `{}` がありません",
                decl.name
            )));
        };
        let expected = field_type_in_ctx(ctx, decl)?;
        if matches!(lit_expr, Expr::Null) {
            if !decl.nullable {
                return Err(Diagnostic::new(format!(
                    "{where_at}: struct {type_name}.{} は null を許しません",
                    decl.name
                )));
            }
            continue;
        }
        let lit_expr = if decl.nullable
            && let Expr::Ternary {
                cond,
                then_expr,
                else_expr,
            } = lit_expr
            && matches!(**then_expr, Expr::Null)
        {
            if !is_condition_type(&infer_expr(ctx, cond, where_at)?) {
                return Err(err(where_at, "nullable フィールドの条件が不正です"));
            }
            else_expr.as_ref()
        } else {
            lit_expr
        };
        let got = match inferred.remove(&decl.name) {
            Some(ty) => ty,
            None => infer_expr(ctx, lit_expr, where_at)?,
        };
        match &expected {
            ValType::Nullable(inner) => {
                if got != **inner {
                    return Err(Diagnostic::new(format!(
                        "{where_at}: struct {type_name}.{} の型が一致しません（期待 {inner:?}、いま {got:?}）",
                        decl.name
                    )));
                }
            }
            other => {
                if got != *other {
                    return Err(Diagnostic::new(format!(
                        "{where_at}: struct {type_name}.{} の型が一致しません（期待 {other:?}、いま {got:?}）",
                        decl.name
                    )));
                }
            }
        }
    }
    for (extra, _) in fields {
        if !st.fields.iter().any(|f| f.name == *extra) {
            return Err(Diagnostic::new(format!(
                "{where_at}: struct {type_name} にフィールド `{extra}` はありません"
            )));
        }
    }
    Ok(())
}

fn lookup_struct_decl<'a>(
    ctx: &'a MethodTypes<'_>,
    name: &str,
) -> Option<&'a crate::ast::StructDecl> {
    ctx.di
        .structs
        .get(name)
        .or_else(|| ctx.extra_structs.get(name))
}

fn infer_new_object(
    ctx: &mut MethodTypes<'_>,
    type_name: &str,
    type_args: &[String],
    entries: &[(Expr, Expr)],
    fields: &[(String, Expr)],
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    if !entries.is_empty() || !type_args.is_empty() {
        return Err(span_diag(
            span,
            format!("object の初期化は `new {type_name} {{ field: … }}` 形式です"),
        ));
    }
    let class = ctx.di.classes[type_name].clone();
    for decl in &class.instance_fields {
        let Some((_, value)) = fields.iter().find(|(n, _)| *n == decl.name) else {
            return Err(span_diag(
                span,
                format!("new {type_name}: フィールド `{}` がありません", decl.name),
            ));
        };
        let expected = crate::sem::object::object_field_type(ctx.di, &class, &decl.name)
            .map_err(|d| span_diag(span, d.message))?;
        let got = if matches!(expected, ValType::NativeHandle(_)) {
            let Expr::Call { callee, args } = value else {
                return Err(span_diag(
                    span,
                    "NativeHandle は取得用 extern の呼び出しで直接初期化してください",
                ));
            };
            infer_extern_call(ctx, callee, args, where_at)?
        } else {
            infer_expr(ctx, value, where_at)?
        };
        if !val_types_assignable(ctx.di, &expected, &got) {
            return Err(span_diag(
                span,
                format!(
                    "new {type_name}: `{}` の型が一致しません（期待 {}、いま {}）",
                    decl.name,
                    format_val_type(&expected),
                    format_val_type(&got)
                ),
            ));
        }
    }
    if let Some((extra, _)) = fields
        .iter()
        .find(|(n, _)| !class.instance_fields.iter().any(|f| f.name == *n))
    {
        return Err(span_diag(
            span,
            format!("object {type_name} にフィールド `{extra}` はありません"),
        ));
    }
    Ok(ValType::Object(type_name.to_string()))
}

fn infer_new_struct(
    ctx: &mut MethodTypes<'_>,
    type_name: &str,
    type_args: &[String],
    entries: &[(Expr, Expr)],
    struct_fields: &[(String, Expr)],
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    if !entries.is_empty() {
        return Err(span_diag(
            span,
            "struct の初期化は `new Point { x: …, y: … }` 形式です（Map の `(key, value)` 構文ではありません）",
        ));
    }
    let decl = ctx
        .di
        .structs
        .get(type_name)
        .ok_or_else(|| span_diag(span, format!("struct `{type_name}` が見つかりません")))?;
    if decl.is_enum() {
        return Err(span_diag(
            span,
            "enum は new を使わず選択肢を指定してください",
        ));
    }
    let mut inferred_fields = HashMap::new();
    let inst_name = if decl.type_params.is_empty() {
        if !type_args.is_empty() {
            return Err(span_diag(
                span,
                format!("struct `{type_name}` に型引数は付けられません"),
            ));
        }
        type_name.to_string()
    } else {
        let inferred;
        let type_args = if type_args.is_empty() {
            inferred = super::specialize::struct_args(
                ctx,
                decl,
                struct_fields,
                where_at,
                &mut inferred_fields,
            )
            .map_err(|d| span_diag(span, d.message))?;
            &inferred
        } else {
            type_args
        };
        let name = crate::sem::generics::ensure_monomorph_in_map(
            ctx.extra_structs,
            &ctx.di.structs,
            decl,
            type_args,
        )
        .map_err(|d| span_diag(span, d.message))?;
        if let Some(uses) = ctx.uses.as_deref_mut() {
            uses.constructed(*span, &name);
        }
        name
    };
    check_literal_fields(ctx, &inst_name, struct_fields, where_at, inferred_fields)?;
    Ok(ValType::Struct(inst_name))
}

fn infer_new_map(
    ctx: &mut MethodTypes<'_>,
    _type_name: &str,
    type_args: &[String],
    entries: &[(Expr, Expr)],
    struct_fields: &[(String, Expr)],
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    if !struct_fields.is_empty() {
        return Err(span_diag(
            span,
            "Map の初期化は `(key, value)` のタプル列です（struct フィールド構文ではありません）",
        ));
    }
    if type_args.len() != 2 {
        return Err(span_diag(
            span,
            "組み込み Map は型引数が 2 個必要です（例: `new Map<string, Point> { … }`）",
        ));
    }
    let key_type = &type_args[0];
    let value_type = &type_args[1];
    if key_type != PRIMITIVE_STRING {
        return Err(span_diag(
            span,
            format!("Map のキー型は `string` のみです（いま: {key_type}）"),
        ));
    }
    if !json_collection_element_allowed(ctx.di, value_type) {
        return Err(span_diag(
            span,
            format!(
                "Map の値型 `{value_type}` が見つかりません（数値 / boolean / string / struct）"
            ),
        ));
    }
    for (key, value) in entries {
        let kt = infer_expr(ctx, key, where_at)?;
        if kt != ValType::String {
            return Err(span_diag(span, "Map 初期化のキーは string です"));
        }
        infer_map_value_expr(ctx, value_type, value, where_at)?;
    }
    Ok(ValType::MapInstance {
        key_type: key_type.clone(),
        value_type: value_type.clone(),
    })
}

fn infer_map_value_expr(
    ctx: &mut MethodTypes<'_>,
    value_type: &str,
    expr: &Expr,
    where_at: &str,
) -> Result<(), Diagnostic> {
    if let Some(expected) = primitive_name_to_val(value_type) {
        if infer_expr(ctx, expr, where_at)? != expected {
            return Err(err(
                where_at,
                format!("Map<string, {value_type}> の値は {value_type} です"),
            ));
        }
        return Ok(());
    }
    match expr {
        Expr::New {
            type_name,
            struct_fields,
            entries,
            type_args,
            field_map: None,
            ..
        } if entries.is_empty() && type_args.is_empty() => {
            if type_name != value_type {
                return Err(err(
                    where_at,
                    format!("Map の値型は {value_type} です（いま: {type_name}）"),
                ));
            }
            check_struct_literal(ctx, type_name, struct_fields, where_at)?;
            Ok(())
        }
        Expr::AnonStructLit { fields } => {
            check_struct_literal(ctx, value_type, fields, where_at)?;
            Ok(())
        }
        _ => {
            if infer_expr(ctx, expr, where_at)? != ValType::Struct(value_type.to_string()) {
                return Err(err(
                    where_at,
                    format!(
                        "Map<string, {value_type}> の値は `new {value_type} {{ … }}` または `{{ x: …, y: … }}` です"
                    ),
                ));
            }
            Ok(())
        }
    }
}

pub(crate) fn list_element_type_name(ty: &ValType) -> Option<String> {
    match ty {
        ValType::ListInstance { element_type, .. } => Some(element_type.clone()),
        ValType::Nullable(inner) => list_element_type_name(inner.as_ref()),
        _ => None,
    }
}

pub(crate) fn map_value_type_name(ty: &ValType) -> Option<String> {
    match ty {
        ValType::MapInstance { value_type, .. } => Some(value_type.clone()),
        ValType::Nullable(inner) => map_value_type_name(inner.as_ref()),
        _ => None,
    }
}

fn collection_element_type(
    ctx: &MethodTypes<'_>,
    element_type: &str,
) -> Result<ValType, Diagnostic> {
    if let Some(v) = primitive_name_to_val(element_type) {
        if matches!(
            v,
            ValType::Double
                | ValType::Int
                | ValType::Number(_)
                | ValType::Bool
                | ValType::String
                | ValType::Decimal
        ) {
            return Ok(v);
        }
    }
    if lookup_struct_decl(ctx, element_type).is_some() {
        return Ok(ValType::Struct(element_type.to_string()));
    }
    if crate::sem::object::runtime_object(ctx.di, element_type).is_some() {
        return Err(Diagnostic::new(format!(
            "コレクションの要素に object `{element_type}` は置けません"
        )));
    }
    Err(Diagnostic::new(format!(
        "コレクションの要素型 `{element_type}` は未対応です（数値 / boolean / string / struct）"
    )))
}

fn infer_index(
    ctx: &mut MethodTypes<'_>,
    object: &Expr,
    index: &Expr,
    write: bool,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    let ot = match infer_expr(ctx, object, where_at)? {
        ValType::Ref(t) if !write => *t,
        ValType::MutRef(t) if !write || matches!(*t, ValType::Array { .. }) => *t,
        ValType::Nullable(inner)
            if matches!(
                inner.as_ref(),
                ValType::ListInstance { .. } | ValType::MapInstance { .. }
            ) =>
        {
            *inner
        }
        other => other,
    };
    let it = infer_expr(ctx, index, where_at)?;
    match ot {
        ValType::Slice(_) if write => return Err(err(where_at, "Slice は読み取り専用です")),
        ValType::Array { .. }
            if write
                && !matches!(object, Expr::Variable { name, .. } if ctx.locals.contains_key(name)||matches!(ctx.params.get(name),Some(ValType::MutRef(_)))) =>
        {
            return Err(err(
                where_at,
                "書き込めるのはローカルの Array だけです。引数は読み取り専用です",
            ));
        }
        ValType::Array { element, .. } | ValType::Slice(element) => {
            if it != ValType::Int {
                return Err(err(where_at, "配列の添字は int です"));
            }
            super::array::check_index(ctx, &ot, object, index)?;
            Ok(element.ty())
        }
        ValType::ListInstance { element_type, .. } => {
            if it != ValType::Int {
                return Err(err(where_at, "List の添字は int である必要があります"));
            }
            collection_element_type(ctx, &element_type).map_err(|d| err(where_at, d.message))
        }
        ValType::MapInstance { value_type, .. } => {
            if it != ValType::String {
                return Err(err(where_at, "Map の添字は string である必要があります"));
            }
            collection_element_type(ctx, &value_type).map_err(|d| err(where_at, d.message))
        }
        _ => Err(err(
            where_at,
            "添字 `[]` は Array、Slice、List、Map で使えます",
        )),
    }
}

fn infer_list_instance_method(
    ctx: &mut MethodTypes<'_>,
    method: &str,
    args: &[Expr],
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
    element_type: &str,
) -> Result<ValType, Diagnostic> {
    let element =
        collection_element_type(ctx, element_type).map_err(|d| span_diag(span, d.message))?;
    let arity = match method {
        "length" | "pop" => 0,
        "add" | "remove" | "at" | "reserve" => 1,
        _ => {
            return Err(span_diag(
                span,
                format!(
                    "List にメソッド {method} がありません（length / add / remove / pop / at / reserve）"
                ),
            ));
        }
    };
    if args.len() != arity {
        return Err(span_diag(
            span,
            format!(
                "引数の個数が合いません: {method} は {arity} 個（いま: {}）",
                args.len()
            ),
        ));
    }
    match method {
        "length" => Ok(ValType::Int),
        "pop" => Ok(element),
        "reserve" => {
            if let Some(uses) = ctx.uses.as_deref_mut() {
                uses.allocation_errors = true;
            }
            if infer_expr(ctx, &args[0], where_at)? != ValType::Int {
                return Err(span_diag(span, "reserve の容量は int です"));
            }
            Ok(ValType::Void)
        }
        "add" => {
            let got = infer_expr(ctx, &args[0], where_at)?;
            if got != element {
                return Err(span_diag(span, "add の引数の型が要素型と一致しません"));
            }
            Ok(ValType::Void)
        }
        "remove" => {
            let got = infer_expr(ctx, &args[0], where_at)?;
            if got != element {
                return Err(span_diag(span, "remove の引数の型が要素型と一致しません"));
            }
            Ok(ValType::Bool)
        }
        "at" => {
            if infer_expr(ctx, &args[0], where_at)? != ValType::Int {
                return Err(span_diag(span, "at の引数は int です"));
            }
            Ok(ValType::Nullable(Box::new(element)))
        }
        _ => unreachable!(),
    }
}

fn infer_map_instance_method(
    ctx: &mut MethodTypes<'_>,
    method: &str,
    args: &[Expr],
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
    value_type: &str,
) -> Result<ValType, Diagnostic> {
    let value = collection_element_type(ctx, value_type).map_err(|d| span_diag(span, d.message))?;
    let arity = match method {
        "size" => 0,
        "get" | "has" | "delete" => 1,
        "set" => 2,
        _ => {
            return Err(span_diag(
                span,
                format!("Map にメソッド {method} がありません（size / set / get / has / delete）"),
            ));
        }
    };
    if args.len() != arity {
        return Err(span_diag(
            span,
            format!(
                "引数の個数が合いません: {method} は {arity} 個（いま: {}）",
                args.len()
            ),
        ));
    }
    match method {
        "size" => Ok(ValType::Int),
        "has" => {
            if infer_expr(ctx, &args[0], where_at)? != ValType::String {
                return Err(span_diag(span, "Map のキーは string です"));
            }
            Ok(ValType::Bool)
        }
        "get" | "delete" => {
            if infer_expr(ctx, &args[0], where_at)? != ValType::String {
                return Err(span_diag(span, "Map のキーは string です"));
            }
            Ok(ValType::Nullable(Box::new(value)))
        }
        "set" => {
            if infer_expr(ctx, &args[0], where_at)? != ValType::String {
                return Err(span_diag(span, "Map のキーは string です"));
            }
            let got = infer_expr(ctx, &args[1], where_at)?;
            if got != value {
                return Err(span_diag(span, "set の値の型が Map の値型と一致しません"));
            }
            Ok(ValType::Void)
        }
        _ => unreachable!(),
    }
}

fn infer_json_decode(
    ctx: &mut MethodTypes<'_>,
    type_args: &[String],
    args: &[Expr],
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    if type_args.len() != 1 {
        return Err(span_diag(
            span,
            "Json.decode は型引数 1 個です。例: Json.decode<User>(text) / Json.decode<List<User>>(text)",
        ));
    }
    let st = &type_args[0];
    let result = if ctx.di.structs.contains_key(st) {
        ValType::Struct(st.clone())
    } else if let Some(element) = json_list_element(st) {
        if !ctx.di.structs.contains_key(&element) {
            return Err(span_diag(
                span,
                format!("Json.decode の List 要素 `{element}` は struct である必要があります"),
            ));
        }
        ValType::ListInstance {
            element_type: element,
            anon_element: None,
        }
    } else {
        return Err(span_diag(
            span,
            format!("Json.decode の型引数 `{st}` は struct か List<struct> である必要があります"),
        ));
    };
    if args.len() != 1 {
        return Err(span_diag(span, "Json.decode は JSON 文字列 1 引数です"));
    }
    if infer_expr(ctx, &args[0], where_at)? != ValType::String {
        return Err(span_diag(
            span,
            "Json.decode の引数は string（例: req.body）です",
        ));
    }
    // The JSON runtime only supports the original numeric wire types.
    // Inspect nested fields too, before generating an incompatible decoder.
    let root = json_list_element(st).unwrap_or_else(|| st.clone());
    let mut todo = vec![root.as_str()];
    let mut seen = std::collections::HashSet::new();
    while let Some(name) = todo.pop() {
        if !seen.insert(name) {
            continue;
        }
        let Some(decl) = ctx.di.structs.get(name) else {
            continue;
        };
        if decl.is_enum() {
            return Err(span_diag(span, "Json.decode の enum は未対応です"));
        }
        for field in &decl.fields {
            let ty = field.type_args.last().unwrap_or(&field.type_name);
            if field.type_name == "Array" {
                return Err(span_diag(
                    span,
                    "Json.decode の Array フィールドは未対応です",
                ));
            }
            if matches!(primitive_name_to_val(ty), Some(ValType::Number(_))) {
                return Err(span_diag(
                    span,
                    format!(
                        "Json.decode は {name}.{} の {ty} に未対応です。int または double に読み込んでから明示変換してください",
                        field.name
                    ),
                ));
            }
            todo.push(ty);
        }
    }
    Ok(result)
}

fn infer_pg_connection_open(
    ctx: &mut MethodTypes<'_>,
    args: &[Expr],
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    if args.len() != 1 {
        return Err(span_diag(
            span,
            "PgConnection.open は conninfo 文字列 1 引数です",
        ));
    }
    if infer_expr(ctx, &args[0], where_at)? != ValType::String {
        return Err(span_diag(span, "PgConnection.open の引数は string です"));
    }
    Ok(ValType::PgConnectionInstance)
}

fn infer_pg_connection_instance_method(
    ctx: &mut MethodTypes<'_>,
    method: &str,
    args: &[Expr],
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    match method {
        "scalar" => {
            if args.len() != 1 {
                return Err(span_diag(
                    span,
                    "PgConnection.scalar は SQL 文字列 1 引数です",
                ));
            }
            if infer_expr(ctx, &args[0], where_at)? != ValType::String {
                return Err(span_diag(span, "PgConnection.scalar の引数は string です"));
            }
            Ok(ValType::Double)
        }
        "close" => {
            if !args.is_empty() {
                return Err(span_diag(span, "PgConnection.close に引数は付けられません"));
            }
            Ok(ValType::Double)
        }
        _ => Err(span_diag(
            span,
            format!("PgConnection ではメソッド {method} は使えません（scalar / close のみ）"),
        )),
    }
}

fn infer_kv_builtin(
    ctx: &mut MethodTypes<'_>,
    method: &str,
    args: &[Expr],
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    match method {
        "set" => {
            if args.len() != 2 {
                return Err(span_diag(
                    span,
                    "Kv.set はキーと値の 2 引数です（いずれも string）",
                ));
            }
            if infer_expr(ctx, &args[0], where_at)? != ValType::String {
                return Err(span_diag(span, "Kv.set の第1引数は string です"));
            }
            if infer_expr(ctx, &args[1], where_at)? != ValType::String {
                return Err(span_diag(span, "Kv.set の第2引数は string です"));
            }
            Ok(ValType::Double)
        }
        "get" => {
            if args.len() != 1 {
                return Err(span_diag(span, "Kv.get はキー 1 引数です（string）"));
            }
            if infer_expr(ctx, &args[0], where_at)? != ValType::String {
                return Err(span_diag(span, "Kv.get の引数は string です"));
            }
            Ok(ValType::String)
        }
        "del" => {
            if args.len() != 1 {
                return Err(span_diag(span, "Kv.del はキー 1 引数です（string）"));
            }
            if infer_expr(ctx, &args[0], where_at)? != ValType::String {
                return Err(span_diag(span, "Kv.del の引数は string です"));
            }
            Ok(ValType::Double)
        }
        _ => Err(span_diag(
            span,
            format!(
                "Kv.{method} は未対応です。組み込みは Kv.set / Kv.get / Kv.del のみです（import 不要）"
            ),
        )),
    }
}

fn infer_http_builtin(
    ctx: &mut MethodTypes<'_>,
    method: &str,
    args: &[Expr],
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    match method {
        HTTP_SERVE_METHOD => {
            check_http_serve(ctx, args, span, where_at)?;
            Ok(ValType::Double)
        }
        HTTP_PARSE_QUERY_METHOD => {
            if args.len() != 1 {
                return Err(span_diag(
                    span,
                    "Http.parseQuery は query 文字列 1 引数です",
                ));
            }
            if infer_expr(ctx, &args[0], where_at)? != ValType::String {
                return Err(span_diag(span, "Http.parseQuery の引数は string です"));
            }
            Ok(ValType::MapInstance {
                key_type: PRIMITIVE_STRING.to_string(),
                value_type: PRIMITIVE_STRING.to_string(),
            })
        }
        HTTP_GET_METHOD => {
            if args.len() != 1 {
                return Err(span_diag(span, "Http.get は URL 文字列 1 引数です"));
            }
            if infer_expr(ctx, &args[0], where_at)? != ValType::String {
                return Err(span_diag(span, "Http.get の引数は string です"));
            }
            Ok(ValType::String)
        }
        _ => Err(span_diag(
            span,
            format!(
                "Http.{method} は未対応です。組み込みは Http.serve / Http.parseQuery / Http.get です（import 不要）"
            ),
        )),
    }
}

pub(crate) fn check_http_serve(
    ctx: &mut MethodTypes<'_>,
    args: &[Expr],
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
) -> Result<(), Diagnostic> {
    if args.len() != 2 {
        return Err(span_diag(
            span,
            "Http.serve は port（double）と this.フィールドの 2 引数です",
        ));
    }
    if infer_expr(ctx, &args[0], where_at)? != ValType::Double {
        return Err(span_diag(
            span,
            "Http.serve の第1引数は double（ポート）です",
        ));
    }
    let handler_class = http_handler_class(ctx, &args[1], span, where_at)?;
    let class = ctx
        .di
        .classes
        .get(&handler_class)
        .ok_or_else(|| err(where_at, format!("クラスが見つかりません: {handler_class}")))?;
    let routes = ctx.di.decorator_artifacts.http_routes.get(&handler_class);
    let handle = class.methods.iter().find(|m| m.name == HTTP_HANDLE_METHOD);
    if handle.is_none() && routes.is_none_or(|r| r.is_empty()) {
        return Err(span_diag(
            span,
            format!(
                "class {handler_class} に `handle(req: HttpRequest)` か ルートデコレータが必要です"
            ),
        ));
    }
    if let Some(routes) = routes {
        if !routes.is_empty() {
            if handle.is_some() {
                return Err(span_diag(
                    span,
                    format!(
                        "class {handler_class}: `handle()` とルートデコレータは同時に使えません"
                    ),
                ));
            }
            if !ctx.di.structs.contains_key(HTTP_REQUEST_STRUCT) {
                return Err(span_diag(
                    span,
                    format!(
                        "struct `{HTTP_REQUEST_STRUCT}` がプログラムにありません（http-types などを import してください）"
                    ),
                ));
            }
            if !ctx.di.structs.contains_key(HTTP_RESPONSE_STRUCT) {
                return Err(span_diag(
                    span,
                    format!("struct `{HTTP_RESPONSE_STRUCT}` がプログラムにありません"),
                ));
            }
            return Ok(());
        }
    }
    let handle = handle.ok_or_else(|| {
        span_diag(
            span,
            format!("class {handler_class} に `handle(req: HttpRequest)` が必要です"),
        )
    })?;
    if handle.params.len() != 1 {
        return Err(span_diag(
            span,
            format!(
                "{handler_class}.handle は仮引数 1 個（`req: HttpRequest`）である必要があります"
            ),
        ));
    }
    let pty = resolve_method_param_type(ctx.di, &handle.params[0].type_name)?;
    if pty != ValType::Struct(HTTP_REQUEST_STRUCT.to_string()) {
        return Err(span_diag(
            span,
            format!(
                "{handler_class}.handle の仮引数は `{HTTP_REQUEST_STRUCT}` 型です（いま: `{}`）",
                handle.params[0].type_name
            ),
        ));
    }
    if !ctx.di.structs.contains_key(HTTP_REQUEST_STRUCT) {
        return Err(span_diag(
            span,
            format!(
                "struct `{HTTP_REQUEST_STRUCT}` がプログラムにありません（http-types などを import してください）"
            ),
        ));
    }
    if !ctx.di.structs.contains_key(HTTP_RESPONSE_STRUCT) {
        return Err(span_diag(
            span,
            format!("struct `{HTTP_RESPONSE_STRUCT}` がプログラムにありません"),
        ));
    }
    match method_return_type(ctx.di, &handler_class, HTTP_HANDLE_METHOD) {
        Ok(ValType::Struct(name)) if name == HTTP_RESPONSE_STRUCT => Ok(()),
        Ok(_) => Err(span_diag(
            span,
            format!(
                "{handler_class}.handle() の戻りは `{HTTP_RESPONSE_STRUCT}` である必要があります"
            ),
        )),
        Err(e) => Err(e),
    }
}

fn http_handler_class(
    ctx: &mut MethodTypes<'_>,
    expr: &Expr,
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
) -> Result<String, Diagnostic> {
    match expr {
        Expr::Field { object, field } if matches!(object.as_ref(), Expr::This) => {
            let ty = field_type(ctx.class, field)
                .ok_or_else(|| err(where_at, format!("未知のフィールドです: {field}")))?;
            if is_primitive_type(ty) {
                return Err(span_diag(
                    span,
                    format!("Http.serve の第2引数はクラス型フィールドです（this.{field}）"),
                ));
            }
            Ok(ty.to_string())
        }
        _ => Err(span_diag(
            span,
            "Http.serve の第2引数は this.フィールド（クラス型）です",
        )),
    }
}

fn infer_extern_call(
    ctx: &mut MethodTypes<'_>,
    callee: &str,
    args: &[Expr],
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    if let Some(t) = super::ffi::builtin(ctx, callee, args, where_at)? {
        return Ok(t);
    }
    let func = ctx.di.extern_fns.get(callee).ok_or_else(|| {
        err(
            where_at,
            format!("未定義の関数です: {callee}（extern で宣言し import してください）"),
        )
    })?;
    if !func.is_extern {
        return Err(err(
            where_at,
            format!("内部エラー: {callee} は extern ではありません"),
        ));
    }
    if args.len() != func.params.len() {
        return Err(err(
            where_at,
            format!(
                "引数の個数が合いません: {callee} は {} 個（いま: {}）",
                func.params.len(),
                args.len()
            ),
        ));
    }
    let param_tys = extern_param_types(ctx.di, func)?;
    for (arg, p) in args.iter().zip(&func.params) {
        let expected = param_tys
            .get(&p.name)
            .cloned()
            .ok_or_else(|| Diagnostic::new("内部エラー: 仮引数型がありません".to_string()))?;
        if let ValType::NativeHandle(tag) = &expected
            && ctx.di.native_releases[tag] == callee
        {
            return Err(err(
                where_at,
                format!("解放関数 {callee} は直接呼び出せません"),
            ));
        }
        if matches!(expected, ValType::NativeHandle(_)) && matches!(arg, Expr::Call { .. }) {
            return Err(err(
                where_at,
                "NativeHandle は所有者に束縛してから使用してください",
            ));
        }
        if func.c_abi && super::ffi::argument(ctx, arg, &expected, where_at)? {
            continue;
        }
        let at = if matches!(expected, ValType::NativeHandle(_))
            && matches!(arg, Expr::Field { object, .. } if matches!(object.as_ref(), Expr::This))
        {
            infer_receiver(ctx, arg, where_at)?
        } else {
            infer_expr(ctx, arg, where_at)?
        };
        if !method_arg_assignable(&expected, &at) {
            return Err(err(
                where_at,
                format!(
                    "引数 `{}` の型が合いません（期待 {}、いま {}）",
                    p.name,
                    format_val_type(&expected),
                    format_val_type(&at)
                ),
            ));
        }
    }
    extern_return_type(ctx.di, func)
}

fn field_type<'a>(class: &'a ClassDecl, field: &str) -> Option<&'a str> {
    class
        .instance_fields
        .iter()
        .find(|f| f.name == field)
        .map(|f| f.type_name.as_str())
        .or_else(|| {
            class
                .ctor_params
                .iter()
                .find(|p| p.name == field)
                .map(|p| p.type_name.as_str())
        })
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

// Supply the payload even when the caller has no typed interceptor.
// An imported declaration must agree with the runtime layout.
pub(super) fn register_error(
    ctx: &mut MethodTypes<'_>,
    name: &str,
    path: &str,
) -> Result<(), Diagnostic> {
    if let Some(decl) = ctx.di.structs.get(name) {
        if !decl.type_params.is_empty()
            || !matches!(decl.fields.as_slice(),[f] if f.name=="code" && f.type_name=="int" && !f.nullable && f.type_args.is_empty())
        {
            return Err(Diagnostic::new(format!(
                "{name} には {path} を使用してください"
            )));
        }
    }
    ctx.extra_structs
        .entry(name.into())
        .or_insert_with(|| StructDecl {
            is_view: false,
            variants: Vec::new(),
            application: None,
            name: name.into(),
            decorators: vec![],
            type_params: vec![],
            fields: vec![StructField {
                name: "code".into(),
                type_name: "int".into(),
                type_args: vec![],
                nullable: false,
            }],
        });
    Ok(())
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
