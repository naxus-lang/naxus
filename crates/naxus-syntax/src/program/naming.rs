//! kebab-case ファイル名 ↔ PascalCase クラス名。

/// `sum-service` → `SumService`
pub fn kebab_stem_to_class(stem: &str) -> String {
    stem.split('-')
        .filter(|s| !s.is_empty())
        .map(|part| {
            let mut chars = part.chars();
            match chars.next() {
                None => String::new(),
                Some(first) => first
                    .to_uppercase()
                    .chain(chars.flat_map(|c| c.to_lowercase()))
                    .collect(),
            }
        })
        .collect()
}

/// `SumService` → `sum-service`（import パス案内用。略語などは規約どおりの kebab ファイル名を想定）
pub fn class_to_kebab_stem(class: &str) -> String {
    let mut out = String::new();
    for (i, ch) in class.chars().enumerate() {
        if ch.is_uppercase() {
            if i > 0 {
                out.push('-');
            }
            out.extend(ch.to_lowercase());
        } else {
            out.push(ch);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn kebab_to_pascal() {
        assert_eq!(kebab_stem_to_class("sum-service"), "SumService");
        assert_eq!(kebab_stem_to_class("app"), "App");
    }

    #[test]
    fn pascal_to_kebab() {
        assert_eq!(class_to_kebab_stem("SumService"), "sum-service");
        assert_eq!(class_to_kebab_stem("App"), "app");
    }
}
