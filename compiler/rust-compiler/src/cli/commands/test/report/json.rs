use super::Report;

pub(super) fn render(records: &[Report], list: bool) {
    print!("[");
    for (i, r) in records.iter().enumerate() {
        if i != 0 {
            print!(",")
        }
        let state = r.state(list);
        print!(
            "{{\"name\":{},\"status\":\"{state}\",\"message\":{}}}",
            json(&r.name()),
            json(r.failure.as_deref().unwrap_or_default())
        );
    }
    println!("]");
}

fn json(s: &str) -> String {
    let mut out = String::from("\"");
    for c in s.chars() {
        match c {
            '"' | '\\' => {
                out.push('\\');
                out.push(c)
            }
            c if c < ' ' => out.push_str(&format!("\\u{:04x}", c as u32)),
            _ => out.push(c),
        }
    }
    out.push('"');
    out
}
