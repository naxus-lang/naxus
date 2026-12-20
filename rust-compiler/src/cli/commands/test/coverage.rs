//! Test-only AST probes. Index the complete src tree first so files that no
//! test reaches still contribute to the denominator.
use super::{Result, err};
use naxus_syntax::{ast::*, manifest::test_path, testing::Suite};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::{Path, PathBuf},
};

#[derive(Ord, PartialOrd, Eq, PartialEq)]
struct Key(PathBuf, u32, u32, Kind);
#[derive(Clone, Copy, Ord, PartialOrd, Eq, PartialEq)]
enum Kind {
    Statement,
    Method,
    Then,
    Else,
    Arm(usize),
}
#[derive(Default)]
pub struct Coverage {
    keys: BTreeMap<Key, usize>,
    files: BTreeSet<PathBuf>,
}
impl Coverage {
    pub fn index(&mut self, path: &Path) -> Result<()> {
        for item in fs::read_dir(path).map_err(err)? {
            let item = item.map_err(err)?;
            let file = item.path();
            let kind = item.file_type().map_err(err)?;
            if kind.is_dir() && !file.join("naxus.toml").exists() {
                self.index(&file)?
            } else if kind.is_file()
                && file.extension().is_some_and(|s| s == "nx")
                && !test_path(&file)
            {
                let source = fs::read_to_string(&file).map_err(err)?;
                let ast = naxus_syntax::parse_source_file(&source)
                    .map_err(|(line, e)| format!("{}:{line}: {e}", file.display()))?;
                self.files.insert(file.clone());
                if let FileDecl::Class(mut c) = ast.decl {
                    self.class(&file, &mut c)
                }
            }
        }
        Ok(())
    }
    fn probe(&mut self, p: &Path, span: SourceSpan, kind: Kind) -> Stmt {
        let key = Key(p.to_owned(), span.line, span.column, kind);
        let next = self.keys.len();
        let id = self.keys.entry(key).or_insert(next);
        Stmt::Expr(Expr::Call {
            callee: "nx_test_cover".into(),
            args: vec![Expr::Int(*id as i64)],
        })
    }
    fn instrument_block(&mut self, p: &Path, b: &mut Block, span: SourceSpan, entry: Option<Kind>) {
        let stmts = std::mem::take(&mut b.stmts);
        let spans = std::mem::take(&mut b.spans);
        if let Some(kind) = entry {
            b.spans.push(span);
            b.stmts.push(self.probe(p, span, kind));
        }
        for (i, mut s) in stmts.into_iter().enumerate() {
            let at = spans.get(i).copied().unwrap_or(span);
            if at.line != 0 && !matches!(s, Stmt::Block(_)) {
                b.stmts.push(self.probe(p, at, Kind::Statement));
                b.spans.push(at);
            }
            match &mut s {
                Stmt::If {
                    then_branch,
                    else_branch,
                    ..
                } => {
                    self.instrument_block(p, then_branch, at, Some(Kind::Then));
                    let other = else_branch.get_or_insert_with(|| Block {
                        spans: vec![],
                        stmts: vec![],
                    });
                    self.instrument_block(p, other, at, Some(Kind::Else));
                }
                Stmt::Match { arms, .. } => {
                    for (j, arm) in arms.iter_mut().enumerate() {
                        self.instrument_block(p, &mut arm.body, at, Some(Kind::Arm(j)))
                    }
                }
                Stmt::Block(body) | Stmt::WithScope { body, .. } | Stmt::For { body, .. } => {
                    self.instrument_block(p, body, at, None)
                }
                _ => (),
            }
            b.stmts.push(s);
            b.spans.push(at);
        }
    }
    fn class(&mut self, p: &Path, c: &mut ClassDecl) {
        for m in &mut c.methods {
            if let Some(at) = m.span {
                self.instrument_block(p, &mut m.body, at, Some(Kind::Method))
            }
        }
    }
    pub fn instrument(&mut self, suite: &Suite, program: &mut Program) {
        for item in &mut program.items {
            if let TopLevel::Class(c) = item
                && let Some(p) = c.source.clone()
                && self.files.contains(&p)
                && !suite.mocks.contains(&c.name)
            {
                self.class(&p, c)
            }
        }
    }
    pub fn summary(&self, root: &Path, log: &Path, color: bool) -> Result<String> {
        let data = match fs::read_to_string(log) {
            Ok(data) => data,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => String::new(),
            Err(e) => return Err(err(e)),
        };
        let hits: BTreeSet<usize> = data
            .lines()
            .map(|s| s.parse().map_err(|_| "invalid coverage data".to_owned()))
            .collect::<Result<_>>()?;
        let mut rows = BTreeMap::<&Path, Row>::new();
        for (Key(file, line, _, kind), id) in &self.keys {
            let row = rows
                .entry(file.strip_prefix(root).unwrap_or(file))
                .or_default();
            row.record(*line, *kind, hits.contains(id));
        }
        Ok(render(&rows, color))
    }
}

#[derive(Copy, Clone, Default)]
struct Count {
    hit: usize,
    total: usize,
}
impl Count {
    fn record(&mut self, hit: bool) {
        self.hit += usize::from(hit);
        self.total += 1;
    }
    fn percent(self) -> String {
        if self.total == 0 {
            return "-".into();
        }
        if self.hit == self.total {
            return "100%".into();
        }
        if self.hit == 0 {
            return "0%".into();
        }
        let value = 100.0 * self.hit as f64 / self.total as f64;
        if value >= 99.95 {
            return ">99.9%".into();
        }
        if value < 0.05 {
            return "<0.1%".into();
        }
        format!("{value:.1}").trim_end_matches(".0").to_owned() + "%"
    }
    fn ratio(self) -> String {
        if self.total == 0 {
            "-".into()
        } else {
            format!("{}/{}", self.hit, self.total)
        }
    }
    fn color(self) -> u8 {
        if self.total == 0 {
            90
        } else if self.hit * 5 >= self.total * 4 {
            32
        } else if self.hit * 2 >= self.total {
            33
        } else {
            31
        }
    }
}

#[derive(Default)]
struct Row {
    lines: BTreeMap<u32, bool>,
    statements: Count,
    functions: Count,
    branches: Count,
}
impl Row {
    fn record(&mut self, line: u32, kind: Kind, hit: bool) {
        match kind {
            Kind::Statement => {
                // A line is covered once any statement starting on it ran.
                // Distinct source columns still count separately for C0.
                *self.lines.entry(line).or_default() |= hit;
                self.statements.record(hit);
            }
            Kind::Method => self.functions.record(hit),
            Kind::Then | Kind::Else | Kind::Arm(_) => self.branches.record(hit),
        }
    }
    fn counts(&self) -> [Count; 4] {
        let lines = Count {
            hit: self.lines.values().filter(|&&v| v).count(),
            total: self.lines.len(),
        };
        [lines, self.functions, self.statements, self.branches]
    }
    fn uncovered(&self) -> String {
        let mut missed = self
            .lines
            .iter()
            .filter_map(|(&line, &hit)| (!hit).then_some(line))
            .peekable();
        let mut ranges = Vec::new();
        while let Some(first) = missed.next() {
            let mut last = first;
            while let Some(next) = missed.next_if(|n| Some(*n) == last.checked_add(1)) {
                last = next
            }
            ranges.push(if first == last {
                first.to_string()
            } else {
                format!("{first}-{last}")
            });
        }
        ranges.join(", ")
    }
}

fn render(rows: &BTreeMap<&Path, Row>, color: bool) -> String {
    use std::fmt::Write;
    let headers = ["Lines", "Funcs", "Stmts", "Branches"];
    let mut totals = [Count::default(); 4];
    let mut width = "All files".len();
    for (file, row) in rows {
        width = width.max(file.to_string_lossy().chars().count());
        for (total, count) in totals.iter_mut().zip(row.counts()) {
            total.total += count.total;
            total.hit += count.hit;
        }
    }
    let widths: [usize; 4] =
        std::array::from_fn(|i| headers[i].len().max(6).max(totals[i].ratio().len()));
    let mut out = String::from("\nCoverage (unit tests)\n");
    let mut rule = "─".repeat(width + 2);
    write!(out, " {:<width$} ", "File").unwrap();
    for (label, w) in headers.iter().zip(widths) {
        write!(out, "│ {label:>w$} ").unwrap();
        rule.push('┼');
        rule.push_str(&"─".repeat(w + 2));
    }
    rule.push_str("┼─────────────────");
    writeln!(out, "│ Uncovered Lines\n{rule}").unwrap();
    let print_row =
        |out: &mut String, file: &str, counts: [Count; 4], uncovered: &str, ratio: bool| {
            write!(out, " {file:<width$} ").unwrap();
            for (count, w) in counts.into_iter().zip(widths) {
                let cell = if ratio {
                    count.ratio()
                } else {
                    count.percent()
                };
                let padded = format!("{cell:>w$}");
                write!(
                    out,
                    "│ {} ",
                    super::report::paint(&padded, count.color(), color && !ratio)
                )
                .unwrap();
            }
            out.push('│');
            if !uncovered.is_empty() {
                write!(out, " {}", super::report::paint(uncovered, 31, color)).unwrap()
            }
            out.push('\n');
        };
    for (file, row) in rows {
        print_row(
            &mut out,
            &file.to_string_lossy(),
            row.counts(),
            &row.uncovered(),
            false,
        );
    }
    writeln!(out, "{rule}").unwrap();
    print_row(&mut out, "All files", totals, "", false);
    print_row(&mut out, "Covered", totals, "", true);
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn statements_on_one_line_have_distinct_probes() {
        let mut coverage = Coverage::default();
        let ast = naxus_syntax::parse_source_file(
            "class Demo { choose(x: int): int { if (x > 0) { return 1; } return 0; } }",
        )
        .unwrap();
        let FileDecl::Class(mut class) = ast.decl else {
            panic!()
        };
        coverage.class(Path::new("src/demo.nx"), &mut class);
        let mut row = Row::default();
        let mut statements = 0;
        for Key(_, line, _, kind) in coverage.keys.keys() {
            let hit = match kind {
                Kind::Statement => {
                    statements += 1;
                    // The false path skips the first return.
                    statements != 2
                }
                Kind::Method | Kind::Else => true,
                _ => false,
            };
            row.record(*line, *kind, hit);
        }
        assert_eq!(row.counts().map(Count::ratio), ["1/1", "1/1", "2/3", "1/2"]);
        assert!(row.uncovered().is_empty());
    }

    #[test]
    fn ranges_are_sorted_and_ignore_partially_covered_lines() {
        let mut row = Row::default();
        for line in [5, 2, 6, 10, 7, 4, 11] {
            row.record(line, Kind::Statement, false)
        }
        row.record(4, Kind::Statement, true);
        row.record(4, Kind::Statement, false);
        row.record(9, Kind::Then, false);
        assert_eq!(row.uncovered(), "2, 5-7, 10-11");
        let rows = BTreeMap::from([(Path::new("src/detail.nx"), row)]);
        let plain = render(&rows, false);
        assert!(plain.contains("Uncovered Lines") && !plain.contains('\x1b'));
        assert!(render(&rows, true).contains("\x1b[31m"));
        let borders: Vec<_> = plain
            .lines()
            .filter(|line| line.contains('│'))
            .map(|line| {
                line.chars()
                    .enumerate()
                    .filter_map(|(i, c)| (c == '│').then_some(i))
                    .collect::<Vec<_>>()
            })
            .collect();
        assert!(borders.windows(2).all(|pair| pair[0] == pair[1]));
    }

    #[test]
    fn rounding_never_hides_incomplete_coverage() {
        assert_eq!(
            Count {
                hit: 9999,
                total: 10000
            }
            .percent(),
            ">99.9%"
        );
        assert_eq!(
            Count {
                hit: 1,
                total: 10000
            }
            .percent(),
            "<0.1%"
        );
        assert_eq!(Count::default().percent(), "-");
        assert_eq!(Count { hit: 1, total: 2 }.percent(), "50%");
        assert_eq!(Count { hit: 2, total: 2 }.percent(), "100%");
    }
}
