//! Read-only editor queries. Source locations are one-based Unicode scalar
//! coordinates and are converted to protocol positions in the language server.
mod imports;
mod tokens;
use crate::{ast::*, di::ResolvedDi, load, parse_source_file, sem::types};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::{Path, PathBuf},
};
use tokens::{Word, at_span, scope_end, words};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    Type,
    Field,
    Method,
    Variable,
    Path,
    Decorator,
}
#[derive(Clone, Debug)]
pub struct Symbol {
    pub name: String,
    pub detail: String,
    pub kind: Kind,
    pub target: Option<(PathBuf, SourceSpan)>,
    pub parameters: Vec<String>,
    ty: String,
}
impl Symbol {
    fn new(name: &str, kind: Kind, detail: &str) -> Self {
        Self {
            name: name.into(),
            detail: detail.into(),
            kind,
            target: None,
            parameters: vec![],
            ty: String::new(),
        }
    }
    fn located(mut self, path: &Path, span: SourceSpan) -> Self {
        self.target = Some((path.to_owned(), span));
        self
    }
    fn value(name: &str, kind: Kind, ty: &str) -> Self {
        let mut s = Self::new(name, kind, &format!("{name}: {ty}"));
        s.ty = ty.to_string();
        s
    }
    fn method(class: &str, name: &str, parameters: Vec<String>, ty: &str) -> Self {
        let suffix = if ty.is_empty() {
            String::new()
        } else {
            format!(": {ty}")
        };
        let mut s = Self::new(
            name,
            Kind::Method,
            &format!("{class}.{name}({}){suffix}", parameters.join(", ")),
        );
        s.parameters = parameters;
        s.ty = ty.into();
        s
    }
}

#[derive(Default)]
struct Index {
    types: BTreeMap<String, Symbol>,
    fields: BTreeMap<String, Vec<Symbol>>,
    locals: BTreeMap<String, Symbol>,
    private: Vec<Symbol>,
    owner: String,
}

fn parameters(m: &MethodDecl) -> Vec<String> {
    m.params
        .iter()
        .map(|p| {
            format!(
                "{}{}: {}",
                if p.is_variadic { "..." } else { "" },
                p.name,
                p.type_name
            )
        })
        .collect()
}

fn type_name(file: &SourceFile) -> Option<&str> {
    match &file.decl {
        FileDecl::Class(c) => Some(&c.name),
        FileDecl::Struct(s) | FileDecl::Enum(s) => Some(&s.name),
        _ => None,
    }
}

impl Index {
    fn add(
        &mut self,
        path: &Path,
        file: &SourceFile,
        tokens: &[Word],
        di: Option<&ResolvedDi>,
        here: bool,
    ) {
        let Some(name) = type_name(file) else { return };
        let Some((decl_at, pair)) = tokens.windows(2).enumerate().find(|(_, pair)| {
            matches!(
                pair[0].text,
                "class" | "namespace" | "object" | "enum" | "struct" | "view"
            ) && pair[1].text == name
        }) else {
            return;
        };
        let kind = if matches!(&file.decl, FileDecl::Class(c) if c.decorators.iter().any(|d| d.name == "decorator"))
        {
            Kind::Decorator
        } else {
            Kind::Type
        };
        let decl = Symbol::new(name, kind, &format!("{} {name}", pair[0].text))
            .located(path, pair[1].span);
        self.types.insert(name.into(), decl);
        let fields = self.fields.entry(name.to_string()).or_default();
        match &file.decl {
            FileDecl::Class(c) => {
                for m in &c.methods {
                    let Some(at) = m.span else { continue };
                    let result = m
                        .return_type_name
                        .clone()
                        .or_else(|| {
                            let di = di?;
                            let class = di.classes.get(name)?;
                            let resolved = class.methods.iter().find(|v| {
                                v.span
                                    .is_some_and(|s| (s.line, s.column) == (at.line, at.column))
                            })?;
                            let ty = types::method_decl_return_type(di, class, resolved).ok()?;
                            Some(if matches!(ty, crate::ValType::Void) {
                                "void".into()
                            } else {
                                types::format_val_type(&ty)
                            })
                        })
                        .unwrap_or_default();
                    fields.push(
                        Symbol::method(name, &m.name, parameters(m), &result).located(path, at),
                    );
                }
                if here {
                    self.owner = c.name.clone();
                    for param in &c.ctor_params {
                        if let Some(span) = param.span {
                            self.private.push(
                                Symbol::value(&param.name, Kind::Field, &param.type_name)
                                    .located(path, span),
                            );
                        }
                    }
                    for f in &c.instance_fields {
                        if let Some(pair) = tokens
                            .windows(2)
                            .find(|p| p[0].text == "private" && p[1].text == f.name)
                        {
                            self.private.push(
                                Symbol::value(&f.name, Kind::Field, &f.type_name)
                                    .located(path, pair[1].span),
                            );
                        }
                    }
                }
            }
            FileDecl::Struct(s) | FileDecl::Enum(s) => {
                let mut start = decl_at + 1;
                for f in &s.fields {
                    if let Some(i) = (start..tokens.len()).find(|&i| {
                        tokens[i].text == f.name
                            && tokens
                                .get(i + 1)
                                .is_some_and(|v| matches!(v.text, ":" | "?"))
                    }) {
                        let mut ty = f.type_name.clone();
                        if !f.type_args.is_empty() {
                            ty.push_str(&format!("<{}>", f.type_args.join(", ")))
                        }
                        if f.nullable {
                            ty.push('?')
                        }
                        fields.push(
                            Symbol::value(&f.name, Kind::Field, &ty).located(path, tokens[i].span),
                        );
                        start = i + 1;
                    }
                }
                for variant in &s.variants {
                    fields.push(
                        Symbol::value(&variant.name, Kind::Field, name).located(path, variant.span),
                    );
                }
            }
            _ => {}
        }
    }

    fn test_api(&mut self, names: &[String], spec: bool) {
        for name in names {
            if !imports::test_names(spec).any(|s| s == name) {
                continue;
            }
            let methods: &[(&str, &[&str], &str)] = match name.as_str() {
                "Expect" => &[
                    ("equal", &["actual", "expected"], "void"),
                    ("notEqual", &["actual", "expected"], "void"),
                    ("greaterThan", &["actual", "expected"], "void"),
                    ("lessThan", &["actual", "expected"], "void"),
                    ("isTrue", &["value"], "void"),
                    ("isFalse", &["value"], "void"),
                    ("isNull", &["value"], "void"),
                    ("isNotNull", &["value"], "void"),
                ],
                "Mock" if !spec => &[("when", &["call"], ""), ("verify", &["call"], "")],
                "TestApp" if spec => &[
                    ("get", &["path: string"], "string"),
                    ("status", &[], "int"),
                    ("port", &[], "int"),
                    ("exitCode", &[], "int"),
                    ("stdout", &[], "string"),
                ],
                _ => &[],
            };
            self.types.insert(
                name.clone(),
                Symbol::new(
                    name,
                    if methods.is_empty() {
                        Kind::Decorator
                    } else {
                        Kind::Type
                    },
                    &format!("@naxus/test · {name}"),
                ),
            );
            for (method, args, result) in methods {
                self.fields
                    .entry(name.clone())
                    .or_default()
                    .push(Symbol::method(
                        name,
                        method,
                        args.iter().map(|s| s.to_string()).collect(),
                        result,
                    ))
            }
        }
    }

    fn locals(
        &mut self,
        path: &Path,
        file: &SourceFile,
        tokens: &[Word],
        cursor: usize,
        di: Option<&ResolvedDi>,
    ) {
        let FileDecl::Class(class) = &file.decl else {
            return;
        };
        for m in &class.methods {
            let Some(start) = m.span.and_then(|span| at_span(tokens, span)) else {
                continue;
            };
            if cursor < start {
                continue;
            }
            let Some(open) = (start..tokens.len()).find(|&i| tokens[i].text == "{") else {
                continue;
            };
            if open <= start || cursor > scope_end(tokens, open) {
                continue;
            }
            for param in &m.params {
                if let Some(word) = tokens[start..open]
                    .windows(2)
                    .find(|p| p[0].text == param.name && p[1].text == ":")
                    .map(|p| &p[0])
                    .or_else(|| {
                        tokens[start + 1..open]
                            .iter()
                            .find(|t| t.text == param.name)
                    })
                {
                    self.locals.insert(
                        param.name.clone(),
                        Symbol::value(&param.name, Kind::Variable, &param.type_name)
                            .located(path, word.span),
                    );
                }
            }
            let mut visible = Vec::new();
            bindings(&m.body, tokens, cursor, &mut visible);
            let stmts: Vec<_> = visible.iter().map(|(_, stmt)| *stmt).collect();
            let types = di
                .map(|di| types::editor_locals(di, class, m, &stmts))
                .unwrap_or_default();
            for (span, stmt) in visible {
                let Stmt::Let { name, type_ann, .. } = stmt else {
                    continue;
                };
                let ty = types
                    .get(name)
                    .or_else(|| type_ann.as_ref().map(|t| &t.name));
                let sym = Symbol::value(name, Kind::Variable, ty.map_or("?", String::as_str))
                    .located(path, span);
                self.locals.insert(name.clone(), sym);
            }
            break;
        }
    }

    fn members(&self, tokens: &[Word], i: usize) -> Vec<Symbol> {
        let mut start = i;
        while start >= 2 && tokens[start - 1].text == "." {
            start -= 2;
        }
        let first = tokens[start].text;
        let mut class = if first == "this" {
            self.owner.as_str()
        } else {
            self.locals.get(first).map_or(first, |s| s.ty.as_str())
        };
        for pos in (start..=i).step_by(2) {
            let fields = self.fields.get(class).into_iter().flatten();
            let private = self
                .private
                .iter()
                .filter(|_| pos == start && first == "this");
            let mut available = fields.chain(private);
            if pos == i {
                return available.cloned().collect();
            }
            let Some(next) = available.find(|s| s.name == tokens[pos + 2].text) else {
                break;
            };
            class = &next.ty;
        }
        vec![]
    }
}

fn bindings<'a>(
    block: &'a Block,
    tokens: &[Word],
    cursor: usize,
    out: &mut Vec<(SourceSpan, &'a Stmt)>,
) {
    for (span, stmt) in block.spans.iter().zip(&block.stmts) {
        let Some(i) = at_span(tokens, *span) else {
            continue;
        };
        if i > cursor {
            break;
        }
        if let Stmt::Let { name, .. } = stmt
            && let Some(id) = tokens.get(i + 1)
            && id.text == name
            && i < cursor
        {
            out.push((id.span, stmt));
        }
        let mut nested = |body: &'a Block| {
            let Some(first) = body.spans.first().and_then(|s| at_span(tokens, *s)) else {
                return;
            };
            if first > 0 && first <= cursor && cursor <= scope_end(tokens, first - 1) {
                bindings(body, tokens, cursor, out)
            }
        };
        match stmt {
            Stmt::If {
                then_branch,
                else_branch,
                ..
            } => {
                nested(then_branch);
                if let Some(b) = else_branch {
                    nested(b)
                }
            }
            Stmt::For { body, .. } | Stmt::Block(body) | Stmt::WithScope { body, .. } => {
                nested(body)
            }
            Stmt::Match { arms, .. } => {
                for arm in arms {
                    nested(&arm.body)
                }
            }
            _ => {}
        }
    }
}

#[derive(Copy, Clone, PartialEq)]
pub enum Query {
    Complete,
    Inspect,
    Call,
}
#[derive(Default)]
pub struct Answer {
    pub symbols: Vec<Symbol>,
    pub argument: usize,
    pub replace: usize,
}
impl Answer {
    fn from(symbols: Vec<Symbol>) -> Self {
        Self {
            symbols,
            ..Default::default()
        }
    }
}

fn saved_types(file: &Path, main: Option<&Path>) -> Option<ResolvedDi> {
    let program = if crate::manifest::test_path(file) {
        let project = crate::manifest::Project::discover(file.parent()?).ok()??;
        crate::testing::Suite::read(&project, file)
            .ok()?
            .program()
            .ok()?
    } else {
        crate::load_program(main?).ok()?
    };
    crate::resolve(&program).ok()
}

/// Query the current document and its direct imports. No build, code generation
/// or execution is required. Incomplete input can use saved declarations.
pub fn query(
    file: &Path,
    main: Option<&Path>,
    source: &str,
    offset: usize,
    query: Query,
) -> Answer {
    let Some(head) = source.get(..offset) else {
        return Answer::default();
    };
    let tokens = words(source);
    let before = tokens.partition_point(|w| w.bytes.start < offset);
    if query == Query::Complete {
        if let Some(t) = tokens[..before]
            .iter()
            .rev()
            .find(|w| matches!(w.text, "from" | ";" | "import"))
            && t.text == "from"
            && t.bytes.end <= offset
        {
            let text = head[t.bytes.end..].trim_start();
            if let Some(path) = text.strip_prefix(['\'', '"'])
                && !path.contains(['\'', '"', '\n'])
            {
                let mut a = Answer::from(imports::paths(file, path));
                a.replace = path.rsplit('/').next().unwrap_or("").encode_utf16().count();
                return a;
            }
        }
        if let Some(i) = tokens[..before]
            .iter()
            .rposition(|w| matches!(w.text, "import" | ";" | "}"))
            && tokens[i].text == "import"
            && let Some(w) = tokens[i..]
                .iter()
                .take_while(|w| w.text != ";")
                .find(|w| w.string)
        {
            return Answer::from(imports::exports(file, w.text.trim_matches(['\'', '"'])));
        }
    }
    let (at, argument) = match query {
        Query::Call => match tokens::call(&tokens, offset) {
            Some(v) => v,
            None => return Answer::default(),
        },
        Query::Inspect => match tokens
            .iter()
            .position(|w| w.bytes.contains(&offset))
            .or_else(|| {
                before
                    .checked_sub(1)
                    .filter(|i| tokens[*i].bytes.end == offset)
            }) {
            Some(i) => (i, 0),
            None => return Answer::default(),
        },
        Query::Complete => (before, 0),
    };
    let Some(unit) = parse_source_file(source).ok().or_else(|| {
        fs::read_to_string(file)
            .ok()
            .and_then(|s| parse_source_file(&s).ok())
    }) else {
        return Answer::default();
    };
    let mut index = Index::default();
    let di = if query == Query::Complete && !tokens[..before].iter().any(|t| t.text == "let") {
        None
    } else {
        saved_types(file, main)
    };
    index.add(file, &unit, &tokens, di.as_ref(), true);
    index.locals(file, &unit, &tokens, at, di.as_ref());
    let mut links = vec![];
    let mut seen = BTreeSet::new();
    for import in &unit.imports {
        if import.path == "@naxus/test" && crate::manifest::test_path(file) {
            index.test_api(&import.names, file.to_string_lossy().ends_with(".spec.nx"));
            continue;
        }
        let link = query == Query::Inspect
            && tokens[at].string
            && tokens[at].text.trim_matches(['\'', '"']) == import.path;
        for expanded in load::expand_official(vec![import.clone()]) {
            for target in load::import_files(file, &expanded.path, expanded.names.is_empty())
                .unwrap_or_default()
            {
                if !seen.insert(target.clone()) {
                    continue;
                }
                let Ok(text) = fs::read_to_string(&target) else {
                    continue;
                };
                let Ok(dep) = parse_source_file(&text) else {
                    continue;
                };
                index.add(&target, &dep, &words(&text), di.as_ref(), false);
                if link && let Some(sym) = type_name(&dep).and_then(|n| index.types.get(n)) {
                    links.push(sym.clone())
                }
            }
        }
    }
    if !links.is_empty() {
        return Answer::from(links);
    }
    let mut start = at;
    if query == Query::Complete
        && at > 0
        && tokens[at - 1].bytes.end == offset
        && tokens[at - 1]
            .text
            .starts_with(|c: char| c.is_alphanumeric() || c == '_')
    {
        start -= 1
    }
    let mut symbols = if start >= 2 && tokens[start - 1].text == "." {
        index.members(&tokens, start - 2)
    } else if start > 0 && tokens[start - 1].text == "@" {
        index
            .types
            .values()
            .filter(|s| s.kind == Kind::Decorator)
            .cloned()
            .collect()
    } else {
        let mut available: Vec<_> = index
            .locals
            .values()
            .chain(index.types.values())
            .cloned()
            .collect();
        if query == Query::Inspect {
            available.extend(index.private);
            available.extend(index.fields.remove(&index.owner).unwrap_or_default());
        }
        available
    };
    if query != Query::Complete {
        symbols.retain(|s| {
            s.name == tokens[at].text && (query != Query::Call || s.kind == Kind::Method)
        });
    }
    Answer {
        symbols,
        argument,
        replace: 0,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn example(text: &str, query_type: Query) -> Answer {
        let offset = text.find('|').unwrap();
        query(
            Path::new("sample.nx"),
            None,
            &text.replace('|', ""),
            offset,
            query_type,
        )
    }

    #[test]
    fn lexical_scope_and_parameters() {
        let src = "class Sample { echo(arg: int): int { if (arg > 0) { let hidden = 1; } let visible: int = 2; return |arg; } }";
        let result = example(src, Query::Complete);
        let has = |name| result.symbols.iter().any(|s| s.name == name);
        assert!(has("arg") && has("visible") && !has("hidden"));
        assert_eq!(example(src, Query::Inspect).symbols[0].detail, "arg: int");
    }

    #[test]
    fn active_parameter_skips_nested_commas() {
        let src = r#"class Sample { join(a: string, b: string): string { return b; }
            run() { return this.join(this.join("a,b", "c"), |"d"); } }"#;
        let answer = example(src, Query::Call);
        assert_eq!(answer.argument, 1);
        assert_eq!(answer.symbols[0].parameters, ["a: string", "b: string"]);
    }

    #[test]
    fn private_fields_require_this() {
        let src =
            "class Sample { private n: int; run(other: Sample) { return other.|run(other); } }";
        assert!(
            !example(src, Query::Complete)
                .symbols
                .iter()
                .any(|s| s.name == "n")
        );
        assert!(
            example(&src.replace("other.", "this."), Query::Complete)
                .symbols
                .iter()
                .any(|s| s.name == "n")
        );
    }

    #[test]
    fn incomplete_import_and_test_scopes() {
        let text = "import { T } from '@naxus/test';";
        let labels = |file: &str| {
            query(Path::new(file), None, text, 9, Query::Complete)
                .symbols
                .into_iter()
                .map(|s| s.name)
                .collect::<Vec<_>>()
        };
        assert!(labels("sample.test.nx").contains(&"Mock".to_string()));
        assert!(!labels("sample.spec.nx").contains(&"Mock".to_string()));
        assert!(labels("sample.spec.nx").contains(&"TestApp".to_string()));
        assert!(labels("sample.nx").is_empty());
        for offset in 0..=text.len() {
            query(Path::new("sample.nx"), None, text, offset, Query::Complete);
        }
        assert_eq!(
            example("import { X } from '@na|", Query::Complete).symbols[0].name,
            "@naxus/"
        );
    }
}
