//! Fold the .nx builder before codegen. Only the connection is a runtime value.
//! The query text is an ordinary constant string: literals, concatenation,
//! the expanded identifier, and a join of the selected names.
//! Unsupported statements must fail here, never disappear during folding.

use crate::ast::StructDecl;
use crate::di::ResolvedDi;
use crate::sem::types::primitive_name_to_val;

/// A compile-time string. `Ident` and `Join` are filled with plain text at the call.
#[cfg(test)]
#[derive(Clone, Debug)]
enum Const {
    Text(String),
    /// The table handle's expanded identifier.
    Ident,
    /// Selected names concatenated with this separator.
    Join(String),
}

#[cfg(test)]
#[derive(Clone, Debug)]
struct Template {
    sql: Vec<Const>,
}

#[cfg(test)]
impl Template {
    /// Substitute the identifier and the joined names, then concatenate.
    /// Quoting stays in the surrounding text.
    pub fn eval(&self, ident: &str, names: &[String]) -> String {
        let mut sql = String::new();
        for piece in &self.sql {
            match piece {
                Const::Text(s) => sql.push_str(s),
                Const::Ident => sql.push_str(ident),
                Const::Join(sep) => sql.push_str(&names.join(sep)),
            }
        }
        sql
    }
}

fn type_pair<'a>(decl: &str, params: &'a [String]) -> Result<(&'a str, &'a str), String> {
    if let [a, b] = params {
        if a != b
            && params.iter().all(|p| {
                !matches!(p.as_str(), "" | "?" | "_") && primitive_name_to_val(p).is_none()
            })
        {
            return Ok((a, b));
        }
    }
    Err(format!("{decl} には異なる型パラメータが 2 個必要です"))
}

fn lookup_struct<'a>(di: &'a ResolvedDi, name: &str) -> Result<&'a StructDecl, String> {
    di.structs
        .get(name)
        .filter(|_| !di.classes.contains_key(name))
        .ok_or_else(|| format!("ジェネリック struct `{name}` が必要です"))
}

// Resolve both the identifier field and the projected column declaration
// from the descriptor itself, even when no schema has been imported yet.
pub(super) fn descriptor<'a>(di: &'a ResolvedDi, name: &str) -> Result<(&'a str, &'a str), String> {
    let decl = lookup_struct(di, name)?;
    let (owner, row) = type_pair(name, &decl.type_params)?;
    let [id, columns] = decl.fields.as_slice() else {
        return Err(format!("{name} には識別子と列の展開が必要です"));
    };
    if id.spread_source().is_some()
        || id.nullable
        || id.type_name != owner
        || !id.type_args.is_empty()
        || columns.spread_source() != Some(row)
        || columns.nullable
        || columns.type_args != [owner, "_"]
        || columns.type_name == name
        || decl.type_params.contains(&columns.type_name)
    {
        return Err(format!("{name} のテーブル識別子または列の展開型が不正です"));
    }
    let column = lookup_struct(di, &columns.type_name)?;
    type_pair(&column.name, &column.type_params)?;
    Ok((&id.name, &column.name))
}

// A symbolic query borrows its owner, never the owner's native handle.
// Each invocation starts with fresh bindings; nothing is put in the DI arena.

#[cfg(test)]
mod tests {
    use super::{Const, Template};

    #[test]
    fn eval_concatenates_the_identifier_and_joined_names() {
        let template = Template {
            sql: vec![
                Const::Text("SELECT \"".into()),
                Const::Join("\", \"".into()),
                Const::Text("\" FROM \"".into()),
                Const::Ident,
                Const::Text("\"".into()),
            ],
        };
        assert_eq!(
            template.eval("users", &["id".into(), "name".into()]),
            "SELECT \"id\", \"name\" FROM \"users\""
        );
    }
}
