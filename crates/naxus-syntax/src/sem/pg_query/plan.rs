//! codegen 用: `from.select.many` を SQL + 行 struct に畳む。

use crate::ast::{ClassDecl, DeclKind, Expr, StructField};
use crate::di::ResolvedDi;
use crate::sem::generics::anonymous_struct_name;
use crate::sem::pg_query::column_list::parse_projection_args;

#[derive(Debug, Clone)]
pub struct PgManyPlan<'a> {
    pub receiver: &'a Expr,
    pub owner: &'a str,
    pub handle_field: &'a str,
    pub sql: String,
    pub row_struct: String,
    pub(super) fields: Vec<StructField>,
}

pub fn plan_pg_many_call<'a>(
    di: &'a ResolvedDi,
    caller: Option<&ClassDecl>,
    call: &'a Expr,
) -> Result<Option<PgManyPlan<'a>>, String> {
    // Codegen only visits calls that passed lexical binding checks.
    plan_with_bindings(di, caller, call, |_| false)
}

pub(super) fn plan_with_bindings<'a>(
    di: &'a ResolvedDi,
    caller: Option<&ClassDecl>,
    call: &'a Expr,
    shadowed: impl Fn(&str) -> bool,
) -> Result<Option<PgManyPlan<'a>>, String> {
    if di.query_templates.is_empty() {
        return Ok(None);
    }
    let Expr::MethodCall {
        receiver: many_receiver,
        method,
        args,
        type_args,
        ..
    } = call
    else {
        return Ok(None);
    };
    let Expr::MethodCall {
        receiver: select_recv,
        method: select_method,
        args: select_args,
        type_args: select_types,
        ..
    } = many_receiver.as_ref()
    else {
        return Ok(None);
    };
    let Expr::MethodCall {
        receiver: from_recv,
        method: from_method,
        args: from_args,
        type_args: from_types,
        ..
    } = select_recv.as_ref()
    else {
        return Ok(None);
    };
    let Expr::Field { object, field } = from_recv.as_ref() else {
        return Ok(None);
    };
    if !matches!(**object, Expr::This) {
        return Ok(None);
    }
    // The JSON helper collector has no caller; inference and emission do.
    let owner = if let Some(c) = caller {
        let mut params = c.ctor_params.iter().filter(|p| p.name == *field);
        let Some(param) = params.next() else {
            return Ok(None);
        };
        if c.kind != DeclKind::Class
            || params.next().is_some()
            || c.instance_fields.iter().any(|p| p.name == *field)
        {
            return Err(format!("クエリの接続 this.{field} を一意に解決できません"));
        }
        Some(&param.type_name)
    } else {
        None
    };
    let mut candidates = di
        .query_templates
        .iter()
        .filter(|t| t.factory == *from_method && owner.is_none_or(|ty| ty == &t.owner))
        .peekable();
    let Some(expected) = candidates.peek() else {
        return Ok(None);
    };
    if !type_args.is_empty() || !select_types.is_empty() || !from_types.is_empty() {
        return Err("クエリの型引数はテーブルと列から推論します".into());
    }
    if !args.is_empty() {
        return Err(format!("{}() に引数は指定できません", expected.terminal));
    }
    let [Expr::Variable { name, .. }] = from_args.as_slice() else {
        return Err(format!(
            "{from_method} の引数がテーブルハンドルではありません"
        ));
    };
    let resolve = |handle: &str| {
        let table = di
            .module_globals
            .get(handle)
            .ok_or_else(|| format!("未知のテーブルハンドルです: {handle}"))?;
        if shadowed(handle) || !di.imported_globals.contains_key(handle) {
            return Err(format!(
                "`{handle}` は import したテーブルハンドルではありません"
            ));
        }
        Ok(table)
    };
    let entry = resolve(name)?;
    let template = candidates.find(|t| {
        t.projection == *select_method
            && t.terminal == *method
            && t.table_type == entry.output
            && t.column_type == entry.mapped
    });
    let Some(template) = template else {
        return Err(format!(
            "{from_method}({name}).{select_method}(…).{method}() のメソッドまたはテーブル・列の型が一致しません"
        ));
    };
    let descriptor = &di
        .structs
        .get(&entry.descriptor)
        .ok_or_else(|| format!("テーブル `{name}` の struct がありません"))?
        .fields;
    let source = di
        .structs
        .get(&entry.source_type)
        .ok_or_else(|| format!("`{name}` の展開元の型がありません"))?;
    let fields = parse_projection_args(entry, descriptor, &source.fields, select_args, resolve)
        .map_err(|e| format!("{select_method}: {e}"))?;
    let col_names: Vec<_> = fields.iter().map(|f| f.name.clone()).collect();
    let sql = template.render(&entry.name, &col_names);
    Ok(Some(PgManyPlan {
        receiver: from_recv,
        owner: &template.owner,
        handle_field: &template.handle_field,
        sql,
        row_struct: anonymous_struct_name(&fields),
        fields,
    }))
}
