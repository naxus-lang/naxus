//! Walk a query call chain of any length and fold it to SQL plus a row struct.
//! The chain is factory, then the projection method, then the terminal method.
//! It is not a fixed three-deep pattern match.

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

struct Step<'a> {
    method: &'a str,
    args: &'a [Expr],
    type_args: &'a [String],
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
    let (steps, root) = peel(call);
    // Shorter chains are typed as ordinary calls so an unfinished factory still
    // asks for the terminal method. The projection may be repeated; the last
    // call supplies the columns.
    if steps.len() < 3 {
        return Ok(None);
    }
    let last = steps.len() - 1;
    let factory = &steps[0];
    let terminal = &steps[last];
    let projections = &steps[1..last];
    let projection = &projections[projections.len() - 1];
    let Expr::Field { object, field } = root else {
        return Ok(None);
    };
    if !matches!(**object, Expr::This) {
        return Ok(None);
    }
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
        .filter(|t| {
            t.factory == factory.method
                && t.terminal == terminal.method
                && owner.is_none_or(|ty| ty == &t.owner)
        })
        .peekable();
    let Some(expected) = candidates.peek() else {
        return Ok(None);
    };
    if steps.iter().any(|step| !step.type_args.is_empty()) {
        return Err("クエリの型引数はテーブルと列から推論します".into());
    }
    if !terminal.args.is_empty() {
        return Err(format!("{}() に引数は指定できません", expected.terminal));
    }
    let [Expr::Variable { name, .. }] = factory.args else {
        return Err(format!(
            "{} の引数がテーブルハンドルではありません",
            factory.method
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
        t.projection == projection.method
            && projections.iter().all(|step| step.method == t.projection)
            && t.table_type == entry.output
            && t.column_type == entry.mapped
    });
    let Some(template) = template else {
        return Err(format!(
            "{}.{}(…).{}() のメソッドまたはテーブル・列の型が一致しません",
            factory.method, projection.method, terminal.method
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
    let fields = parse_projection_args(entry, descriptor, &source.fields, projection.args, resolve)
        .map_err(|e| format!("{}: {e}", projection.method))?;
    let col_names: Vec<_> = fields.iter().map(|f| f.name.clone()).collect();
    let sql = template.eval(&entry.name, &col_names);
    Ok(Some(PgManyPlan {
        receiver: root,
        owner: &template.owner,
        handle_field: &template.handle_field,
        sql,
        row_struct: anonymous_struct_name(&fields),
        fields,
    }))
}

fn peel(expr: &Expr) -> (Vec<Step<'_>>, &Expr) {
    let mut steps = Vec::new();
    let mut cur = expr;
    while let Expr::MethodCall {
        receiver,
        method,
        args,
        type_args,
        ..
    } = cur
    {
        steps.push(Step {
            method,
            args,
            type_args,
        });
        cur = receiver;
    }
    steps.reverse();
    (steps, cur)
}
