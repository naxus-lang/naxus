pub(crate) fn intern_string_literal(pool: &mut Vec<String>, s: &str) -> usize {
    if let Some(i) = pool.iter().position(|x| x == s) {
        return i;
    }
    pool.push(s.to_string());
    pool.len() - 1
}

pub(crate) fn emit_string_literals(
    out: &mut String,
    literals: &[String],
    live: &std::collections::HashSet<&str>,
) {
    for (i, lit) in literals.iter().enumerate() {
        if !live.contains(format!("naxus.str.{i}").as_str()) {
            continue;
        }
        let escaped = llvm_escape_c_string(lit);
        let n = lit.len();
        let buf = n + 1;
        out.push_str(&format!(
            "@.naxus.str.{i}.data = private unnamed_addr constant [{buf} x i8] c\"{escaped}\\00\", align 1\n"
        ));
        out.push_str(&format!(
            "@naxus.str.{i} = private constant %Naxus.String {{ ptr getelementptr inbounds ([{buf} x i8], ptr @.naxus.str.{i}.data, i32 0, i32 0), i64 {n} }}\n",
        ));
    }
    if !literals.is_empty() {
        out.push('\n');
    }
}

fn llvm_escape_c_string(s: &str) -> String {
    let mut out = String::new();
    for b in s.bytes() {
        match b {
            b'\\' => out.push_str("\\5C"),
            b'"' => out.push_str("\\22"),
            b'\n' => out.push_str("\\0A"),
            b'\r' => out.push_str("\\0D"),
            b'\t' => out.push_str("\\09"),
            32..=126 => out.push(b as char),
            _ => out.push_str(&format!("\\{:02X}", b)),
        }
    }
    out
}
