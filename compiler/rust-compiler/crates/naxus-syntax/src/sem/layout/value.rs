//! Physical storage of concrete values. No LLVM types or allocator policy.
use crate::sem::{
    generics::ensure_monomorph_in_map,
    types::{resolve_type_ref, split_angle_type},
};
use crate::{
    Numeric, ValType,
    ast::{Expr, StructDecl, TypeRef},
    di::ResolvedDi,
};
use std::collections::{BTreeMap, HashMap, HashSet};

#[derive(Clone, Copy, Debug)]
pub struct TargetLayout {
    pub pointer: u64,
    pub wide_align: u64,
    pub max_align: u64,
}
pub const LP64: TargetLayout = TargetLayout {
    pointer: 8,
    wide_align: 8,
    max_align: 64,
};
pub const I686: TargetLayout = TargetLayout {
    pointer: 4,
    wide_align: 4,
    max_align: 8,
};
// The C runtime currently requires LP64. Cross-target layout tests supply
// their own profile without enabling unsupported code generation.
pub const TARGET: TargetLayout = LP64;
#[derive(Default, Clone, Copy, Debug)]
pub struct Options {
    pub c: bool,
    pub align: Option<u64>,
}
#[derive(Clone, Debug)]
pub struct FieldLayout {
    pub offset: u64,
    pub value_offset: u64,
}
#[derive(Clone, Debug)]
pub struct TypeLayout {
    pub size: u64,
    pub align: u64,
    pub fields: Vec<FieldLayout>,
    pub payload_size: u64,
    pub needs_byte: bool,
}
pub type Layouts = BTreeMap<String, TypeLayout>;
impl TypeLayout {
    fn scalar(size: u64, align: u64) -> Self {
        Self {
            size,
            align,
            fields: vec![],
            payload_size: 0,
            needs_byte: false,
        }
    }
    pub fn stride(&self) -> u64 {
        self.size
    }
}
fn overflow() -> String {
    "型サイズが対象環境の上限を超えています".into()
}
pub(super) fn round(n: u64, a: u64) -> Result<u64, String> {
    n.checked_next_multiple_of(a).ok_or_else(overflow)
}
impl TargetLayout {
    pub fn scalar(self, name: &str) -> TypeLayout {
        let n = if name == "boolean" {
            1
        } else if let Some(num) = Numeric::named(name) {
            u64::from(num.bits() / 8)
        } else {
            self.pointer
        };
        TypeLayout::scalar(n, if n == 8 { self.wide_align } else { n })
    }
    fn sequence(self, name: &str, args: &[String]) -> Result<TypeLayout, String> {
        match crate::sequence_type(name, args).map_err(|e| e.message)? {
            ValType::Array { element, len } => {
                let item = self.scalar(element.name());
                Ok(TypeLayout::scalar(
                    item.stride().checked_mul(len.into()).ok_or_else(overflow)?,
                    item.align,
                ))
            }
            ValType::Slice(_) => Ok(TypeLayout::scalar(
                round(self.pointer, self.wide_align)? + 8,
                self.pointer.max(self.wide_align),
            )),
            _ => unreachable!(),
        }
    }
}
struct Builder<'a> {
    target: TargetLayout,
    di: &'a ResolvedDi,
    extra: &'a HashMap<String, StructDecl>,
    active: HashSet<String>,
    done: Layouts,
}
pub(crate) fn options(di: &ResolvedDi, decl: &StructDecl) -> Options {
    let base = decl.application.as_ref().map_or(&decl.name, |a| &a.name);
    di.decorator_artifacts
        .layouts
        .get(base)
        .copied()
        .unwrap_or_default()
}
impl Builder<'_> {
    fn get(&mut self, name: &str) -> Result<TypeLayout, String> {
        let Some(st) = self.extra.get(name).or_else(|| self.di.structs.get(name)) else {
            return Ok(self.target.scalar(name));
        };
        if let Some(l) = self.done.get(name) {
            return Ok(l.clone());
        }
        if !st.type_params.is_empty() {
            return Err(format!("{name}: 具体型が必要です"));
        }
        if self.active.len() >= 256 {
            return Err(format!("{name}: 値型の入れ子が深すぎます"));
        }
        if !self.active.insert(name.into()) {
            return Err(format!("{name}: 値型の配置が循環しています"));
        }
        let opts = options(self.di, st);
        let mut out = TypeLayout::scalar(0, 1);
        if st.is_enum() {
            let tag = self.target.scalar("int");
            out = tag.clone();
            for ty in st.variants.iter().filter_map(|v| v.payload.as_deref()) {
                let child = self.get(ty)?;
                out.align = out.align.max(child.align);
                out.payload_size = out.payload_size.max(child.size.max(1));
            }
            if out.payload_size != 0 {
                out.payload_size = round(out.payload_size, out.align.max(8))?;
                out.size = round(tag.size, out.align)?
                    .checked_add(out.payload_size)
                    .ok_or_else(overflow)?;
            }
        } else {
            if opts.c && st.fields.is_empty() {
                return Err(format!("{name}: C 互換の空 struct は未対応です"));
            }
            for f in &st.fields {
                let ty = f.type_name.as_str();
                if opts.c {
                    let compatible = Numeric::named(ty).is_some()
                        || (ty == "Array"
                            && f.type_args
                                .first()
                                .is_some_and(|t| Numeric::named(t).is_some())
                            && f.type_args
                                .get(1)
                                .is_some_and(|n| n.parse::<u32>().is_ok_and(|x| x > 0)))
                        || self
                            .extra
                            .get(ty)
                            .or_else(|| self.di.structs.get(ty))
                            .is_some_and(|s| options(self.di, s).c);
                    if f.nullable || !compatible {
                        return Err(format!("{name}.{}: C 互換ではないフィールドです", f.name));
                    }
                }
                let child = if ty == "Array" {
                    self.target.sequence(ty, &f.type_args)?
                } else {
                    self.get(ty)?
                };
                let tagged = f.nullable && !matches!(ty, "string" | "decimal");
                let offset = round(out.size, if tagged { 1 } else { child.align })?;
                let value_offset = round(
                    offset.checked_add(u64::from(tagged)).ok_or_else(overflow)?,
                    child.align,
                )?;
                out.fields.push(FieldLayout {
                    offset,
                    value_offset,
                });
                out.size = value_offset.checked_add(child.size).ok_or_else(overflow)?;
                out.align = out.align.max(child.align);
            }
            if let Some(a) = opts.align {
                if a < out.align || a > self.target.max_align || !a.is_power_of_two() {
                    return Err(format!(
                        "{name}: アラインメントは {} 以上 {} 以下の 2 のべき乗です",
                        out.align, self.target.max_align
                    ));
                }
                out.align = a;
            }
            out.needs_byte = out.size == 0;
            out.size = round(out.size.max(1), out.align)?;
        }
        if out.size
            > if self.target.pointer == 4 {
                i32::MAX as u64
            } else {
                i64::MAX as u64
            }
        {
            return Err(overflow());
        }
        self.active.remove(name);
        self.done.insert(name.into(), out.clone());
        Ok(out)
    }
}
/// Always build from declarations. A checked program may already carry a table for a different target.
pub fn compute(di: &ResolvedDi, target: TargetLayout) -> Result<Layouts, String> {
    let mut b = Builder {
        di,
        target,
        extra: &HashMap::new(),
        active: HashSet::new(),
        done: Layouts::new(),
    };
    let mut names: Vec<_> = di
        .structs
        .values()
        .filter(|s| s.type_params.is_empty())
        .map(|s| &s.name)
        .collect();
    names.sort();
    for name in names {
        b.get(name)?;
    }
    Ok(b.done)
}
/// Field-name completion uses the same generic expansion as a layout query.
pub fn complete_fields(di: &ResolvedDi, tr: &TypeRef) -> Vec<String> {
    let mut extra = HashMap::new();
    let Some(decl) = di.structs.get(&tr.name).or_else(|| di.views.get(&tr.name)) else {
        return vec![];
    };
    let decl = if !tr.type_args.is_empty() {
        let Ok(name) = ensure_monomorph_in_map(&mut extra, &di.structs, decl, &tr.type_args) else {
            return vec![];
        };
        extra.get(&name).unwrap_or_else(|| &di.structs[&name])
    } else {
        decl
    };
    decl.fields
        .iter()
        .filter(|f| f.spread_source().is_none())
        .map(|f| f.name.clone())
        .collect()
}

pub fn query(
    di: &ResolvedDi,
    extra: &mut HashMap<String, StructDecl>,
    op: &str,
    types: &[String],
    args: &[Expr],
) -> Result<u64, String> {
    let [ty] = types else {
        return Err(format!("{op} には型を 1 個指定してください"));
    };
    let (name, type_args) = split_angle_type(ty).unwrap_or_else(|| (ty.clone(), vec![]));
    let tr = TypeRef { name, type_args };
    let name = match tr.name.as_str() {
        "Ref" | "MutRef" | "Ptr" | "Array" | "Slice" | "List" | "Map" => {
            resolve_type_ref(di, &tr).map_err(|e| e.message)?;
            tr.name.clone()
        }
        _ if !tr.type_args.is_empty() => {
            let decl = di
                .structs
                .get(&tr.name)
                .ok_or_else(|| format!("未知の型 {}", tr.name))?;
            ensure_monomorph_in_map(extra, &di.structs, decl, &tr.type_args)
                .map_err(|e| e.message)?
        }
        _ if di.structs.contains_key(ty)
            || extra.contains_key(ty)
            || Numeric::named(ty).is_some()
            || matches!(ty.as_str(), "string" | "decimal" | "boolean") =>
        {
            ty.clone()
        }
        _ => return Err(format!("{op}: サイズを取得できない型です: {ty}")),
    };
    let mut b = Builder {
        di,
        target: TARGET,
        extra,
        active: HashSet::new(),
        done: Layouts::new(),
    };
    let layout = if matches!(name.as_str(), "Ref" | "MutRef" | "Ptr") {
        TypeLayout::scalar(TARGET.pointer, TARGET.pointer)
    } else if matches!(name.as_str(), "Array" | "Slice") {
        TARGET.sequence(&name, &tr.type_args)?
    } else {
        match di.layouts.get(&name) {
            Some(checked) => checked.clone(),
            None => b.get(&name)?,
        }
    };
    match (op, args) {
        ("sizeOf", []) => Ok(layout.size),
        ("alignOf", []) => Ok(layout.align),
        ("offsetOf", [Expr::String(field)]) => {
            let st = extra
                .get(&name)
                .or_else(|| di.structs.get(&name))
                .filter(|s| !s.is_enum())
                .ok_or("offsetOf には struct が必要です")?;
            let i = st
                .fields
                .iter()
                .position(|f| &f.name == field)
                .ok_or_else(|| format!("{ty} にフィールド {field} がありません"))?;
            Ok(layout.fields[i].offset)
        }
        ("offsetOf", _) => {
            Err("offsetOf にはフィールド名の文字列リテラルを 1 個指定してください".into())
        }
        _ => Err(format!("{op} に値の引数は指定できません")),
    }
}
