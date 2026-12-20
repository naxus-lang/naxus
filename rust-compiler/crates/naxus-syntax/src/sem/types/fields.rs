use super::construct::lookup_struct_decl;
use super::resolve::resolve_named_type;
use super::{
    ClassDecl, Diagnostic, Expr, HashMap, LIST_BUILTIN, MAP_BUILTIN, MethodTypes, PRIMITIVE_DOUBLE,
    PRIMITIVE_NATIVE, PRIMITIVE_STRING, ResolvedDi, StructDecl, StructField, ValType, err,
    infer_expr, is_primitive_type, view_field_type,
};

pub(super) fn resolve_field_inner(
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
        "Array" => crate::sem::array::sequence_type("Array", &field.type_args),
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

pub(super) fn json_collection_element_allowed(di: &ResolvedDi, name: &str) -> bool {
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

pub(super) fn struct_field_val_type_in_ctx(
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
pub(super) fn field_type_in_ctx(
    ctx: &MethodTypes<'_>,
    field: &StructField,
) -> Result<ValType, Diagnostic> {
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

pub(crate) fn is_private_double(class: &ClassDecl, field: &str) -> bool {
    private_field_type(class, field) == Some(PRIMITIVE_DOUBLE)
}

pub(crate) fn private_field_type<'a>(class: &'a ClassDecl, field: &str) -> Option<&'a str> {
    let mut fields = class.instance_fields.iter().filter(|f| f.name == field);
    let first = fields.next()?;
    (fields.next().is_none() && !class.ctor_params.iter().any(|p| p.name == field))
        .then_some(first.type_name.as_str())
}

pub(super) fn field_type<'a>(class: &'a ClassDecl, field: &str) -> Option<&'a str> {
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

// Supply the payload even when the caller has no typed interceptor.
// An imported declaration must agree with the runtime layout.
pub(in crate::sem) fn register_error(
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

pub(super) fn infer_field(
    ctx: &mut MethodTypes<'_>,
    object: &Expr,
    field: &str,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    if matches!(object, Expr::This) && crate::sem::object::is_runtime_object(ctx.di, ctx.class) {
        return crate::sem::object::object_field_type(ctx.di, ctx.class, field)
            .map_err(|d| err(where_at, d.message));
    }
    if matches!(object, Expr::This) {
        let ty_name = field_type(ctx.class, field)
            .ok_or_else(|| err(where_at, format!("未知のフィールドです: {field}")))?;
        if private_field_type(ctx.class, field) == Some("int") {
            return Ok(ValType::Int);
        }
        if is_private_double(ctx.class, field) {
            return Ok(ValType::Double);
        }
        if let Some(tag) = crate::sem::ffi::slot(ty_name) {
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
                format!("this.{field} は値として使えません（メソッド呼び出しを使ってください）"),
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
            .find(|f| f.name == field)
            .ok_or_else(|| err(where_at, "view にフィールドがありません"))?;
        return view_field_type(ctx.di, f);
    }
    let via_ref = crate::ast::root_name(object).is_some_and(|n| {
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
        let nested = ctx
            .di
            .classes
            .get(&class_name)
            .ok_or_else(|| err(where_at, format!("クラスが見つかりません: {class_name}")))?;
        let ty_name = field_type(nested, field)
            .ok_or_else(|| err(where_at, format!("未知のフィールドです: {field}")))?;
        if ty_name == PRIMITIVE_NATIVE || crate::sem::ffi::slot(ty_name).is_some() {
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
            ValType::ListInstance { .. } | ValType::MapInstance { .. } | ValType::Nullable(_)
        )
    {
        return Err(err(
            where_at,
            "参照経由でコレクション・nullable は取り出せません",
        ));
    }
    Ok(t)
}
