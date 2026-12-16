//! Compile-time namespace constructors. Resolve declarations, not the spelling
//! of calls. Only a single pure return expression may disappear during folding.

use std::collections::HashMap;

use crate::ast::{ClassDecl, DeclKind, Expr, FieldMap, MethodDecl, Stmt, StructDecl, StructField};
use crate::sem::generics::ensure_monomorph_in_map;
use crate::sem::types::{is_primitive_type, split_angle_type};

type Structs = HashMap<String, StructDecl>;

pub struct Constructors<'a> {
    methods: HashMap<(&'a str, &'a str), Constructor<'a>>,
}

enum Constructor<'a> {
    Literal {
        wrapper: &'a str,
        value: &'a str,
    },
    Map {
        input: String,
        wrapper: String,
        output: &'a str,
        mapped: &'a str,
    },
}

#[derive(Clone, Debug)]
pub struct Expansion {
    pub name: String,
    pub source_type: String,
    pub descriptor: String,
    pub output: String,
    pub mapped: String,
}

impl<'a> Constructors<'a> {
    pub fn check(
        classes: &'a HashMap<String, ClassDecl>,
        structs: &Structs,
    ) -> Result<Self, String> {
        let mut methods = HashMap::new();
        for ns in classes.values().filter(|c| c.kind == DeclKind::Namespace) {
            if !ns.type_params.is_empty() || !ns.decorators.is_empty() {
                return Err(format!(
                    "namespace {} に型引数やデコレータは指定できません",
                    ns.name
                ));
            }
            for method in &ns.methods {
                let key = (ns.name.as_str(), method.name.as_str());
                let ctor = check_constructor(method, structs)
                    .map_err(|e| format!("{}.{}: {e}", ns.name, method.name))?;
                if methods.insert(key, ctor).is_some() {
                    return Err(format!("{}.{} が重複しています", ns.name, method.name));
                }
            }
        }
        Ok(Self { methods })
    }

    fn resolve<'b>(&'b self, call: &'b Expr) -> Result<(&'b Constructor<'b>, &'b [Expr]), String> {
        let Expr::MethodCall {
            receiver,
            method,
            args,
            type_args,
            ..
        } = call
        else {
            return Err("モジュール定数には namespace のメソッド呼び出しが必要です".into());
        };
        let Expr::Variable { name, .. } = receiver.as_ref() else {
            return Err("namespace 名を指定してください".into());
        };
        if !type_args.is_empty() {
            return Err("namespace の型引数は引数から推論します".into());
        }
        let ctor = self
            .methods
            .get(&(name.as_str(), method.as_str()))
            .ok_or_else(|| format!("未定義の namespace メソッドです: {name}.{method}"))?;
        Ok((ctor, args))
    }

    /// Invert `...R: F<_>` field by field, then use the same monomorphizer
    /// as an ordinary `new` for both the argument and result declarations.
    pub fn expand(&self, call: &Expr, structs: &mut Structs) -> Result<Expansion, String> {
        let (ctor, args) = self.resolve(call)?;
        let Constructor::Map {
            input,
            wrapper,
            output,
            mapped,
        } = ctor
        else {
            return Err("モジュール定数にはフィールド展開を返すメソッドが必要です".into());
        };
        let [Expr::String(name), Expr::AnonStructLit { fields }] = args else {
            return Err("引数は名前の文字列リテラルとフィールドのオブジェクトです".into());
        };
        if name.is_empty() || name.contains('\0') || fields.is_empty() {
            return Err("名前とフィールドを空にはできません".into());
        }
        let mut inferred = Vec::with_capacity(fields.len());
        for (key, init) in fields {
            let (ctor, args) = self.resolve(init)?;
            let Constructor::Literal {
                wrapper: actual,
                value,
            } = ctor
            else {
                return Err(format!("`{key}` には {wrapper}<_> が必要です"));
            };
            if actual != wrapper || !args.is_empty() {
                return Err(format!(
                    "`{key}` には引数なしで {wrapper}<_> を返すメソッドが必要です"
                ));
            }
            inferred.push(StructField {
                name: key.clone(),
                nullable: false,
                type_name: (*value).into(),
                type_args: vec![],
            });
        }
        let source_type = super::generics::anonymous_struct_name(&inferred);
        let mut instances = HashMap::new();
        if !structs.contains_key(&source_type) {
            instances.insert(
                source_type.clone(),
                StructDecl {
                    is_view: false,
                    variants: Vec::new(),
                    application: None,
                    name: source_type.clone(),
                    decorators: vec![],
                    type_params: vec![],
                    fields: inferred,
                },
            );
        }
        let mut instantiate = |base: &str, args: &[String]| {
            ensure_monomorph_in_map(&mut instances, structs, &structs[base], args)
                .map_err(|e| e.message)
        };
        instantiate(input, std::slice::from_ref(&source_type))?;
        let descriptor = instantiate(output, &[format!("{name:?}"), source_type.clone()])?;
        structs.extend(instances);
        Ok(Expansion {
            name: name.clone(),
            source_type,
            descriptor,
            output: (*output).into(),
            mapped: (*mapped).into(),
        })
    }
}

fn check_constructor<'a>(
    method: &'a MethodDecl,
    structs: &Structs,
) -> Result<Constructor<'a>, String> {
    if !method.decorators.is_empty() || method.params.iter().any(|p| p.is_variadic) {
        return Err("namespace の定数生成にデコレータや可変長引数は使えません".into());
    }
    let [
        Stmt::Return(Expr::New {
            type_name,
            type_args,
            entries,
            struct_fields,
            field_map,
            ..
        }),
    ] = method.body.stmts.as_slice()
    else {
        return Err("namespace の定数生成は `return new ...;` のみ対応しています".into());
    };
    let decl = structs
        .get(type_name)
        .ok_or_else(|| format!("未知の struct: {type_name}"))?;
    if !entries.is_empty()
        || decl.type_params.len() != type_args.len()
        || method
            .return_type_name
            .as_deref()
            .and_then(split_angle_type)
            != Some((type_name.clone(), type_args.clone()))
    {
        return Err(format!("戻り型と new {type_name} の型引数が一致しません"));
    }
    if let Some(map) = field_map {
        return check_map(
            method,
            structs,
            decl,
            type_name,
            type_args,
            struct_fields,
            map,
        );
    }
    let [value] = type_args.as_slice() else {
        return Err("フィールドの記述子には型引数が 1 個必要です".into());
    };
    if !method.params.is_empty() || !method.type_params.is_empty() || !is_primitive_type(value) {
        return Err("フィールドの記述子は引数なしでプリミティブ型を指定してください".into());
    }
    check_fields(decl, type_args, struct_fields, &[])?;
    Ok(Constructor::Literal {
        wrapper: type_name,
        value,
    })
}

fn check_map<'a>(
    method: &'a MethodDecl,
    structs: &Structs,
    decl: &StructDecl,
    output: &'a str,
    args: &[String],
    fields: &[(String, Expr)],
    map: &'a FieldMap,
) -> Result<Constructor<'a>, String> {
    let ([n, r], [name, source]) = (method.type_params.as_slice(), method.params.as_slice()) else {
        return Err("フィールド変換は名前と展開元の型引数・引数を受け取ります".into());
    };
    let (input, input_args) =
        split_angle_type(&source.type_name).ok_or("展開元はジェネリック struct です")?;
    if n == r
        || name.name == source.name
        || name.type_name != *n
        || args != method.type_params
        || input_args.as_slice() != std::slice::from_ref(r)
        || map.source != source.name
    {
        return Err("フィールド変換の型引数または展開元が一致しません".into());
    }
    let input_decl = structs
        .get(&input)
        .ok_or_else(|| format!("未知の展開元: {input}"))?;
    let ([row], [src]) = (
        input_decl.type_params.as_slice(),
        input_decl.fields.as_slice(),
    ) else {
        return Err("展開元は `...Row: F<_>;` のみの struct です".into());
    };
    if src.spread_source() != Some(row) || src.type_args != ["_"] {
        return Err("展開元からフィールド型を逆推論できません".into());
    }
    let [fixed, spread] = decl.fields.as_slice() else {
        return Err("変換先には名前フィールドと展開フィールドが必要です".into());
    };
    let [(key, Expr::Variable { name: binding, .. })] = fields else {
        return Err("名前の引数を変換先の固定フィールドに渡してください".into());
    };
    let Expr::New {
        type_name,
        type_args,
        entries,
        struct_fields,
        field_map: None,
        ..
    } = &map.body
    else {
        return Err("mapFields の式は struct の new です".into());
    };
    if fixed.name != *key
        || *binding != name.name
        || fixed.type_name != decl.type_params[0]
        || fixed.nullable
        || !fixed.type_args.is_empty()
        || spread.spread_source() != Some(&decl.type_params[1])
        || spread.type_args != [decl.type_params[0].as_str(), "_"]
        || *type_name != spread.type_name
        || *type_args != [n.as_str(), "_"]
        || !entries.is_empty()
    {
        return Err("mapFields の結果が展開フィールドの宣言と一致しません".into());
    }
    let target = structs
        .get(type_name)
        .ok_or_else(|| format!("未知の型: {type_name}"))?;
    let [key, value, index] = &map.bindings;
    if key == value || key == index || value == index {
        return Err("mapFields の仮引数が重複しています".into());
    }
    check_fields(
        target,
        type_args,
        struct_fields,
        &[(key, "string"), (index, "int")],
    )?;
    Ok(Constructor::Map {
        input,
        wrapper: src.type_name.clone(),
        output,
        mapped: type_name,
    })
}

fn check_fields(
    decl: &StructDecl,
    args: &[String],
    fields: &[(String, Expr)],
    bindings: &[(&str, &str)],
) -> Result<(), String> {
    if decl.type_params.len() != args.len() || decl.fields.len() != fields.len() {
        return Err(format!("{} の初期化が不正です", decl.name));
    }
    for field in &decl.fields {
        let (_, value) = fields
            .iter()
            .find(|(name, _)| *name == field.name)
            .ok_or_else(|| format!("{}.{} がありません", decl.name, field.name))?;
        let actual = match value {
            Expr::Int(_) => "int",
            Expr::Number(_) => "double",
            Expr::String(_) => "string",
            Expr::Bool(_) => "boolean",
            Expr::Variable { name, .. } => bindings
                .iter()
                .find(|(var, _)| *var == name)
                .map(|(_, ty)| *ty)
                .ok_or_else(|| format!("未定義の変数: {name}"))?,
            _ => return Err("定数のフィールドはリテラルまたは変換の引数に限定されます".into()),
        };
        let expected =
            crate::sem::generics::substitute_type_ref(&field.type_name, &decl.type_params, args)
                .map_err(|e| e.message)?;
        if !field.type_args.is_empty() || actual != expected {
            return Err(format!(
                "{}.{} は {expected} です（指定: {actual}）",
                decl.name, field.name
            ));
        }
    }
    Ok(())
}
