//! Read-only editor queries. Source locations are one-based Unicode scalar
//! coordinates and are converted to protocol positions in the language server.
mod imports;
mod index;
mod tokens;
use crate::{ast::*, di::ResolvedDi, load, parse_source_file, sem::types};
use index::{Index, type_name};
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
    pub fn new(name: &str, kind: Kind, detail: &str) -> Self {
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
#[path = "editor.test.rs"]
mod tests;
