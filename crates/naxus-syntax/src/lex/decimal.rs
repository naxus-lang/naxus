// Literals and the syntax crate's JSON decoder use the same canonical
// spelling as the runtime. No limit on significant digits or scale.
pub(crate) fn canonical(text: &str) -> Option<String> {
    let unsigned = text.strip_prefix(['+', '-']).unwrap_or(text);
    let (whole, frac) = match unsigned.split_once('.') {
        Some((_, "")) => return None,
        Some(parts) => parts,
        None => (unsigned, ""),
    };
    if whole.is_empty()
        || !whole
            .bytes()
            .chain(frac.bytes())
            .all(|c| c.is_ascii_digit())
    {
        return None;
    }
    let whole = whole.trim_start_matches('0');
    let frac = frac.trim_end_matches('0');
    let mut result = String::new();
    if text.starts_with('-') && !(whole.is_empty() && frac.is_empty()) {
        result.push('-');
    }
    result.push_str(if whole.is_empty() { "0" } else { whole });
    if !frac.is_empty() {
        result.push('.');
        result.push_str(frac);
    }
    Some(result)
}
