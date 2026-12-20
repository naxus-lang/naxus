use super::Report;

pub(super) fn render(records: &[Report], failed: usize, skipped: usize) {
    println!(
        "<testsuite name=\"naxus\" tests=\"{}\" failures=\"{failed}\" skipped=\"{skipped}\">",
        records.len()
    );
    for r in records {
        print!("<testcase name=\"{}\">", xml(&r.name()));
        if r.case.skip {
            print!("<skipped/>")
        } else if let Some(detail) = &r.failure {
            print!("<failure>{}</failure>", xml(detail))
        }
        println!("</testcase>");
    }
    println!("</testsuite>");
}

fn xml(s: &str) -> String {
    s.chars()
        .filter(|c| !c.is_control() || matches!(c, '\t' | '\n' | '\r'))
        .collect::<String>()
        .replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
}

#[cfg(test)]
#[path = "junit.test.rs"]
mod tests;
