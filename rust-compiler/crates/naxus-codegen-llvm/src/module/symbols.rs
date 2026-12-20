//! Names used by both declarations and references. Keep the generated ABI stable.

pub(crate) fn type_symbol(class: &str) -> String {
    format!("%{class}")
}

pub(crate) fn method_symbol(class: &str, method: &str) -> String {
    format!("{class}_{method}")
}

pub(crate) fn init_symbol(class: &str) -> String {
    format!("{class}_init")
}
