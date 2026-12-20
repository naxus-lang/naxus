use super::*;

#[derive(Default)]
pub(super) struct Index {
    pub(super) types: BTreeMap<String, Symbol>,
    pub(super) fields: BTreeMap<String, Vec<Symbol>>,
    pub(super) locals: BTreeMap<String, Symbol>,
    pub(super) private: Vec<Symbol>,
    pub(super) owner: String,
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

pub(super) fn type_name(file: &SourceFile) -> Option<&str> {
    match &file.decl {
        FileDecl::Class(c) => Some(&c.name),
        FileDecl::Struct(s) | FileDecl::Enum(s) => Some(&s.name),
        _ => None,
    }
}

impl Index {
    pub(super) fn add(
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

    pub(super) fn test_api(&mut self, names: &[String], spec: bool) {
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

    pub(super) fn locals(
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

    pub(super) fn members(&self, tokens: &[Word], i: usize) -> Vec<Symbol> {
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
