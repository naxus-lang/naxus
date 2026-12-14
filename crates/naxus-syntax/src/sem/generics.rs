//! struct 型パラメータの単態化（路線 A 土台）。

use std::collections::{HashMap, HashSet};
use std::fmt::Write;

use crate::ast::{StructDecl, StructField};
use crate::diagnostic::Diagnostic;
use crate::sem::builtin::{LIST_BUILTIN, MAP_BUILTIN};
use crate::sem::types::{PRIMITIVE_STRING, is_primitive_type, split_angle_type};

/// Anonymous layouts are identified by ordered, concrete fields, never by
/// the name of a variable or a library type. `.` cannot occur in an nx ident.
pub(crate) fn anonymous_struct_name(fields: &[StructField]) -> String {
    let mut name = String::from(".anon");
    for f in fields {
        write!(
            name,
            ".{}.{}{}.{}",
            f.name,
            u8::from(f.nullable),
            f.type_name.len(),
            f.type_name
        )
        .unwrap();
    }
    name
}

/// `Box` + `["Point"]` → `Box_Point`
pub fn monomorph_struct_name(base: &str, type_args: &[String]) -> String {
    let mut name = base.to_string();
    for arg in type_args {
        name.push('_');
        if !is_literal(arg) && arg.ends_with('>') {
            if let Some((base, args)) = split_angle_type(arg) {
                name.push_str(&monomorph_struct_name(&base, &args));
                continue;
            }
        }
        if arg.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_') {
            name.push_str(arg);
        } else {
            // リテラルの引用符・記号を LLVM 名に含めず、異なる値は区別する。
            name.push_str("lit");
            for byte in arg.bytes() {
                write!(name, "{byte:02x}").unwrap();
            }
        }
    }
    name
}

pub fn substitute_type_ref(
    type_name: &str,
    type_params: &[String],
    type_args: &[String],
) -> Result<String, Diagnostic> {
    if let Some(i) = type_params.iter().position(|p| p == type_name) {
        return type_args
            .get(i)
            .cloned()
            .ok_or_else(|| Diagnostic::new("内部エラー: 型引数の数が不足しています"));
    }
    if !is_literal(type_name) {
        if let Some((base, mut args)) = split_angle_type(type_name) {
            for arg in &mut args {
                *arg = substitute_type_ref(arg, type_params, type_args)?;
            }
            return Ok(format!("{base}<{}>", args.join(", ")));
        }
    }
    Ok(type_name.to_string())
}

fn is_literal(arg: &str) -> bool {
    arg.len() >= 2 && arg.starts_with('"') && arg.ends_with('"')
}

fn field_type(arg: String) -> String {
    if is_literal(&arg) {
        PRIMITIVE_STRING.to_string()
    } else {
        arg
    }
}

pub(crate) fn check_arity(decl: &StructDecl, type_args: &[String]) -> Result<(), Diagnostic> {
    if decl.type_params.is_empty() {
        return Err(Diagnostic::new(format!(
            "struct `{}` は型パラメータを持ちません",
            decl.name
        )));
    }
    if type_args.len() != decl.type_params.len() {
        return Err(Diagnostic::new(format!(
            "struct `{}` の型引数は {} 個必要です（いま: {} 個）",
            decl.name,
            decl.type_params.len(),
            type_args.len()
        )));
    }
    Ok(())
}

/// `_` は展開元のフィールド型。通常のフィールドや型パラメータには使えない。
pub(crate) fn validate_spread(st: &StructDecl, field: &StructField) -> Result<(), Diagnostic> {
    let placeholders = field
        .type_args
        .iter()
        .flat_map(|arg| arg.split(['<', ',', '>']))
        .filter(|arg| arg.trim() == "_")
        .count();
    let Some(source) = field.spread_source() else {
        if field.type_name == "_" || placeholders != 0 {
            return Err(Diagnostic::new("`_` はフィールド展開でのみ使えます"));
        }
        return Ok(());
    };
    if !st.type_params.iter().any(|p| p == source) {
        return Err(Diagnostic::new(format!(
            "展開元 `{source}` は struct `{}` の型パラメータにしてください",
            st.name
        )));
    }
    if field.nullable {
        return Err(Diagnostic::new("フィールド展開には `?` を付けられません"));
    }
    if field.type_name == "_" && field.type_args.is_empty() {
        return Ok(());
    }
    if matches!(field.type_name.as_str(), LIST_BUILTIN | MAP_BUILTIN | "_") || placeholders != 1 {
        return Err(Diagnostic::new(
            "フィールド展開には `_` を 1 個含むジェネリック struct を指定してください（例: Box<_>）",
        ));
    }
    Ok(())
}

/// 型引数は入れ子の単態化が終わるまでリテラル型のまま保つ。
fn expand_decl<'a>(
    decl: &StructDecl,
    type_args: &[String],
    lookup: impl Fn(&str) -> Option<&'a StructDecl>,
) -> Result<StructDecl, Diagnostic> {
    let subst = |ty: &str| substitute_type_ref(ty, &decl.type_params, type_args);
    let mut fields = Vec::new();
    let mut names = HashSet::new();
    let mut push = |field: StructField| {
        if !names.insert(field.name.clone()) {
            return Err(Diagnostic::new(format!(
                "struct `{}` のフィールド `{}` が重複しています",
                decl.name, field.name
            )));
        }
        fields.push(field);
        Ok(())
    };
    for field in &decl.fields {
        validate_spread(decl, field)?;
        if field.type_name == MAP_BUILTIN {
            return Err(Diagnostic::new(
                "ジェネリック struct の Map フィールドは MVP 未対応です",
            ));
        }
        let mut template = field.clone();
        for arg in &mut template.type_args {
            *arg = subst(arg)?;
        }
        let Some(source) = field.spread_source() else {
            if template.type_args.is_empty() {
                template.type_name = field_type(subst(&field.type_name)?);
            } else if template.type_name == LIST_BUILTIN {
                if template.type_args.len() != 1 {
                    return Err(Diagnostic::new("List フィールドは型引数 1 個です"));
                }
                template.type_args = template.type_args.into_iter().map(field_type).collect();
            }
            push(template)?;
            continue;
        };
        let ty = subst(source)?;
        let row = lookup(&ty)
            .filter(|s| s.type_params.is_empty())
            .ok_or_else(|| {
                Diagnostic::new(format!(
                    "展開元 `...{source}` には具体的な struct が必要です（いま: `{ty}`）"
                ))
            })?;
        for original in &row.fields {
            if template.type_name == "_" {
                push(original.clone())?;
                continue;
            }
            if matches!(original.type_name.as_str(), LIST_BUILTIN | MAP_BUILTIN) {
                return Err(Diagnostic::new(format!(
                    "フィールド `{}` の型 `{}` は `_` に展開できません",
                    original.name, original.type_name
                )));
            }
            let mut mapped = template.clone();
            mapped.name.clone_from(&original.name);
            mapped.nullable = original.nullable;
            let element = if original.type_args.is_empty() {
                original.type_name.clone()
            } else {
                format!("{}<{}>", original.type_name, original.type_args.join(", "))
            };
            for arg in &mut mapped.type_args {
                *arg = substitute_type_ref(arg, &["_".into()], std::slice::from_ref(&element))?;
            }
            push(mapped)?;
        }
    }
    Ok(StructDecl {
        decorators: Vec::new(),
        name: monomorph_struct_name(&decl.name, type_args),
        type_params: Vec::new(),
        fields,
    })
}

/// 宣言単体での単態化。展開元や入れ子の宣言が必要な場合は `ensure_monomorph_in_map`。
pub fn monomorph_struct_decl(
    decl: &StructDecl,
    type_args: &[String],
) -> Result<StructDecl, Diagnostic> {
    check_arity(decl, type_args)?;
    for arg in type_args {
        if decl.type_params.contains(arg) {
            return Err(Diagnostic::new(format!(
                "型引数に型パラメータ `{arg}` を渡せません"
            )));
        }
    }
    expand_decl(decl, type_args, |_| None)
}

pub fn ensure_monomorph_in_map(
    map: &mut HashMap<String, StructDecl>,
    structs: &HashMap<String, StructDecl>,
    decl: &StructDecl,
    type_args: &[String],
) -> Result<String, Diagnostic> {
    materialize(map, structs, decl, type_args, &mut HashSet::new())
}

fn materialize(
    map: &mut HashMap<String, StructDecl>,
    structs: &HashMap<String, StructDecl>,
    decl: &StructDecl,
    type_args: &[String],
    active: &mut HashSet<String>,
) -> Result<String, Diagnostic> {
    check_arity(decl, type_args)?;
    let mut args = type_args.to_vec();
    for arg in &mut args {
        if is_primitive_type(arg) || is_literal(arg) {
            continue;
        }
        if let Some((base, nested)) = split_angle_type(arg) {
            *arg = materialize_named(map, structs, &base, &nested, active)?;
        } else if structs
            .get(arg)
            .or_else(|| map.get(arg))
            .is_none_or(|s| !s.type_params.is_empty())
        {
            return Err(Diagnostic::new(format!(
                "struct `{}` の型引数 `{arg}` は未知の型か、具体型ではありません",
                decl.name
            )));
        }
    }
    let lookup = |ty: &str| structs.get(ty).or_else(|| map.get(ty));
    let name = monomorph_struct_name(&decl.name, &args);
    if lookup(&name).is_some() {
        return Ok(name);
    }
    // `A<T> { next: A<Box<T>>; }` は合成名が毎回変わるので、宣言名で巡回を検出する。
    if !active.insert(decl.name.clone()) {
        return Err(Diagnostic::new(format!(
            "struct `{name}` の単態化に循環があります"
        )));
    }
    let mut concrete = expand_decl(decl, &args, lookup)?;
    for field in &mut concrete.fields {
        if field.type_name == "Array" {
            super::array::sequence_type("Array", &field.type_args)?;
            continue;
        }
        if field.type_args.is_empty()
            || matches!(field.type_name.as_str(), LIST_BUILTIN | MAP_BUILTIN)
        {
            continue;
        }
        field.type_name =
            materialize_named(map, structs, &field.type_name, &field.type_args, active)?;
        field.type_args.clear();
    }
    active.remove(&decl.name);
    map.insert(name.clone(), concrete);
    Ok(name)
}

fn materialize_named(
    map: &mut HashMap<String, StructDecl>,
    structs: &HashMap<String, StructDecl>,
    name: &str,
    args: &[String],
    active: &mut HashSet<String>,
) -> Result<String, Diagnostic> {
    if let Some(template) = structs.get(name) {
        return materialize(map, structs, template, args, active);
    }
    let template = map
        .get(name)
        .cloned()
        .ok_or_else(|| Diagnostic::new(format!("struct `{name}` が見つかりません")))?;
    materialize(map, structs, &template, args, active)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{ast::FileDecl, parse_source_file};

    fn parse(src: &str) -> StructDecl {
        let FileDecl::Struct(decl) = parse_source_file(src).unwrap().decl else {
            panic!("struct expected");
        };
        decl
    }

    #[test]
    fn nested_spread_uses_both_maps_and_retains_literal_identity() {
        let wrapper = parse("struct Wrapper<Name, Row> { tag: Name; ...Row: Tagged<Name, _>; }");
        let row = parse("struct Data { id: int; }");
        let tagged = parse("struct Tagged<N, T> { tag: N; data: Box<T>; }");
        let inner = parse("struct Box<T> { value: T; }");
        let structs = HashMap::from([(inner.name.clone(), inner)]);
        let mut map = HashMap::from([(row.name.clone(), row), (tagged.name.clone(), tagged)]);
        let mut names = HashSet::new();
        for tag in ["\"a-b\"", "\"a b\"", "\"東京\""] {
            let args = [tag.to_string(), "Data".to_string()];
            let name = ensure_monomorph_in_map(&mut map, &structs, &wrapper, &args).unwrap();
            assert!(name.bytes().all(|b| b == b'_' || b.is_ascii_alphanumeric()));
            let fields = &map[&name].fields;
            assert_eq!(fields[0].type_name, "string");
            let nested = &map[&fields[1].type_name];
            assert!(names.insert(nested.name.clone()));
            assert_eq!(nested.fields[0].type_name, "string");
            assert_eq!(nested.fields[1].type_name, "Box_int");
            assert_eq!(map["Box_int"].fields[0].type_name, "int");
        }
    }

    #[test]
    fn recursive_instantiation_does_not_cache_incomplete_types() {
        let decl = parse("struct Recursive<T> { child: Recursive<T>; }");
        let structs = HashMap::from([(decl.name.clone(), decl.clone())]);
        let mut map = HashMap::new();
        let err = ensure_monomorph_in_map(&mut map, &structs, &decl, &["int".into()]).unwrap_err();
        assert!(err.message.contains("循環"));
        assert!(map.is_empty());
    }
}
