use super::*;

/// Aligned sizes include tail padding. Object layouts are synthesized after
/// semantic checking and inherit their embedded fields' alignment.
pub(super) fn allocate_value(di: &ResolvedDi, name: &str, size: &str) -> String {
    let align = di
        .layouts
        .get(name)
        .map(|l| l.align)
        .or_else(|| {
            name.starts_with("obj.").then(|| {
                di.structs[name]
                    .fields
                    .iter()
                    .filter_map(|f| di.layouts.get(&f.type_name).map(|l| l.align))
                    .max()
                    .unwrap_or(1)
            })
        })
        .unwrap_or(1);
    if align >= 16 {
        format!("@aligned_alloc(i64 {align}, i64 {size})")
    } else {
        format!("@malloc(i64 {size})")
    }
}
