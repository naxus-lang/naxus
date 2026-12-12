//! 可変長引数の列参照を検証し、選択順にフィールドを返す。

use std::collections::HashSet;

use crate::ast::{Expr, StructField};
use crate::sem::generics::monomorph_struct_name;
use crate::sem::namespace::Expansion;

pub(super) fn parse_projection_args<'a>(
    table: &Expansion,
    fields: &[StructField],
    source: &[StructField],
    args: &[Expr],
    resolve: impl Fn(&str) -> Result<&'a Expansion, String>,
) -> Result<Vec<StructField>, String> {
    if args.is_empty() {
        return Err("列を 1 個以上指定してください".into());
    }
    let literal = format!("{:?}", table.name);
    let mut columns = Vec::with_capacity(args.len());
    let mut seen = HashSet::new();
    for arg in args {
        let Expr::Field { object, field } = arg else {
            return Err("引数には `テーブル.列名` 形式の列参照を指定してください".into());
        };
        let Expr::Variable { name, .. } = object.as_ref() else {
            return Err("列参照には import したテーブル名が必要です".into());
        };
        let owner = resolve(name)?;
        // The export name locates the declaration. The literal, not that
        // spelling or the shape of the row, binds the first type argument.
        if owner.descriptor != table.descriptor {
            return Err(format!(
                "列 `{name}.{field}` は `{}` と同じテーブルに属している必要があります",
                table.name
            ));
        }
        let Some(col) = source.iter().find(|c| c.name == *field) else {
            return Err(format!(
                "テーブル `{}` に列 `{field}` がありません",
                owner.name
            ));
        };
        let expected =
            monomorph_struct_name(&table.mapped, &[literal.clone(), col.type_name.clone()]);
        if !fields.iter().any(|f| {
            f.name == *field
                && f.type_name == expected
                && f.type_args.is_empty()
                && f.nullable == col.nullable
        }) {
            return Err(format!(
                "`{name}.{field}` の型がテーブルの行型と一致しません"
            ));
        }
        if !seen.insert(field) {
            return Err(format!("列 `{field}` が重複しています"));
        }
        columns.push(col.clone());
    }
    Ok(columns)
}
