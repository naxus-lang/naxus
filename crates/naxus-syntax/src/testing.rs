//! Compile a suite through the same loader, DI, and type checks as a normal App.
//! Only the suite itself has test intrinsics. Its dependencies are ordinary sources.
use crate::{
    ast::*,
    load::{SourceLoader, load_with},
    manifest::{Project, test_path},
    parse_source_file,
};
use std::{
    collections::BTreeSet,
    fs,
    path::{Path, PathBuf},
};
mod mocks;
type Result<T> = std::result::Result<T, String>;

#[derive(Clone, Debug)]
pub struct Case {
    pub label: String,
    pub method: String,
    pub line: u32,
    pub skip: bool,
    pub timeout: u64,
}

pub struct Suite {
    pub path: PathBuf,
    pub cases: Vec<Case>,
    pub spec: bool,
    pub port: Option<u16>,
    source: SourceFile,
    pub mocks: mocks::Mocks,
    spec_dir: PathBuf,
}

fn parse(path: &Path) -> Result<SourceFile> {
    let text = fs::read_to_string(path).map_err(|e| format!("{}: {e}", path.display()))?;
    parse_source_file(&text).map_err(|(l, e)| format!("{}:{l}: {e}", path.display()))
}

fn call(name: &str, args: Vec<Expr>) -> Expr {
    Expr::Call {
        callee: name.into(),
        args,
    }
}
fn comparison(lhs: Expr, op: &str, rhs: Expr) -> Expr {
    Expr::Binary {
        op: op.into(),
        left: Box::new(lhs),
        right: Box::new(rhs),
    }
}
fn block(stmts: Vec<Stmt>, span: SourceSpan) -> Block {
    Block {
        spans: vec![span; stmts.len()],
        stmts,
    }
}
fn named(e: &Expr, key: &str) -> bool {
    matches!(e,Expr::Variable{name,..} if name==key)
}
fn fail(message: String) -> Stmt {
    Stmt::Expr(call("nx_test_fail", vec![Expr::String(message)]))
}

fn assertion(
    stmt: &mut Stmt,
    at: &str,
    span: SourceSpan,
    imports: &BTreeSet<String>,
    spec: bool,
    server: bool,
) -> Result<()> {
    let Stmt::Expr(Expr::MethodCall {
        receiver,
        method,
        args,
        ..
    }) = stmt
    else {
        return Ok(());
    };
    if !named(receiver, "Expect") {
        return Ok(());
    }
    if !imports.contains("Expect") {
        return Err(format!("{at}: Expect を import してください"));
    }
    for arg in &mut *args {
        if let Expr::MethodCall {
            receiver,
            method,
            args,
            ..
        } = arg
            && named(receiver, "TestApp")
        {
            if !spec || !imports.contains("TestApp") {
                return Err(format!("{at}: TestApp は spec 専用です"));
            }
            let symbol = match (server, method.as_str(), args.as_slice()) {
                (false, "stdout", []) => "nx_test_stdout",
                (false, "exitCode", []) => "nx_test_exit",
                (true, "port", []) => "nx_test_port",
                (true, "get", [_]) => "nx_test_get",
                (true, "status", []) => "nx_test_http_status",
                _ => {
                    return Err(format!(
                        "{at}: TestApp.{} の引数または @Server の指定を確認してください",
                        method
                    ));
                }
            };
            *arg = call(symbol, std::mem::take(args));
        }
    }
    let cond = match (method.as_str(), args.as_slice()) {
        ("equal", [a, b]) => comparison(a.clone(), "==", b.clone()),
        ("notEqual", [a, b]) => comparison(a.clone(), "!=", b.clone()),
        ("greaterThan", [a, b]) => comparison(a.clone(), ">", b.clone()),
        ("lessThan", [a, b]) => comparison(a.clone(), "<", b.clone()),
        ("isTrue", [a]) => a.clone(),
        ("isFalse", [a]) => comparison(a.clone(), "==", Expr::Bool(false)),
        ("isNull", [a]) => comparison(a.clone(), "==", Expr::Null),
        ("isNotNull", [a]) => comparison(a.clone(), "!=", Expr::Null),
        _ => return Err(format!("{at}: Expect.{method} の名前または引数が不正です")),
    };
    let msg = format!("{at}: Expect.{method} failed");
    *stmt = Stmt::If {
        cond,
        then_branch: block(vec![], span),
        else_branch: Some(block(vec![fail(msg)], span)),
    };
    Ok(())
}

fn transform(b: &mut Block, f: &mut impl FnMut(&mut Stmt, SourceSpan) -> Result<()>) -> Result<()> {
    for (i, stmt) in b.stmts.iter_mut().enumerate() {
        match stmt {
            Stmt::If {
                then_branch,
                else_branch,
                ..
            } => {
                transform(then_branch, f)?;
                if let Some(other) = else_branch {
                    transform(other, f)?;
                }
            }
            Stmt::For { body, .. } | Stmt::WithScope { body, .. } | Stmt::Block(body) => {
                transform(body, f)?
            }
            Stmt::Match { arms, .. } => {
                for a in arms {
                    transform(&mut a.body, f)?;
                }
            }
            _ => (),
        }
        f(stmt, b.spans.get(i).copied().unwrap_or_default())?;
    }
    Ok(())
}

impl Suite {
    pub fn read(p: &Project, path: &Path) -> Result<Self> {
        let path = path.canonicalize().map_err(|e| e.to_string())?;
        let spec = path.to_string_lossy().ends_with(".spec.nx");
        let base = if spec { "spec" } else { "src" };
        if !test_path(&path) || !path.starts_with(p.root.join(base)) {
            return Err(format!(
                "{}: src/**/*.test.nx または spec/**/*.spec.nx に配置してください",
                path.display()
            ));
        }
        let mut source = parse(&path)?;
        let mut imports = BTreeSet::new();
        for import in &source.imports {
            if import.path == "@naxus/test" {
                if import.names.is_empty() {
                    return Err("@naxus/test は名前指定で import してください".into());
                }
                for n in &import.names {
                    if !matches!(
                        n.as_str(),
                        "Test"
                            | "Spec"
                            | "Expect"
                            | "BeforeEach"
                            | "AfterEach"
                            | "Skip"
                            | "Timeout"
                            | "TestApp"
                            | "Mock"
                            | "Server"
                    ) {
                        return Err(format!("未知のテスト API: {n}"));
                    }
                    imports.insert(n.clone());
                }
            }
        }
        source.imports.retain(|i| i.path != "@naxus/test");
        let FileDecl::Class(cls) = &mut source.decl else {
            return Err("テストクラスが必要です".into());
        };
        let expected = crate::naming::kebab_stem_to_class(
            &path
                .file_stem()
                .unwrap()
                .to_string_lossy()
                .replace('.', "-"),
        );
        if cls.name != expected || cls.kind != DeclKind::Class {
            return Err(format!("{}: class {expected} が必要です", path.display()));
        }
        let mut mocks = mocks::Mocks::default();
        let mut port = None;
        let mut other = vec![];
        for d in cls.decorators.drain(..) {
            if d.name == "#Mock" {
                if spec || !imports.contains("Mock") {
                    return Err("@Mock() は Mock を import した実装テスト専用です".into());
                }
                let [Expr::String(name)] = d.args.as_slice() else {
                    unreachable!()
                };
                let param = cls.ctor_params.iter().find(|p| p.name == *name).unwrap();
                mocks.register(name, &param.type_name)?;
            } else if d.name == "Server" && spec && imports.contains("Server") && port.is_none() {
                let [Expr::Int(n)] = d.args.as_slice() else {
                    return Err("@Server(port) が必要です".into());
                };
                port = Some(
                    u16::try_from(*n)
                        .ok()
                        .filter(|n| *n > 0)
                        .ok_or("不正なポート")?,
                );
            } else {
                other.push(d)
            }
        }
        cls.decorators = other;
        let mut cases = vec![];
        let mut before = vec![];
        let mut fixtures = BTreeSet::new();
        let mut after = vec![];
        let mut names = BTreeSet::new();
        let mut asynchronous = false;
        for m in &mut cls.methods {
            let line = m.span.map_or(1, |s| s.line);
            let at = format!("{}:{line}", path.display());
            if m.name == "run" {
                return Err(format!("{at}: run はテストランナーの予約名です"));
            }
            let invoke = if m.is_async {
                format!("await this.{}();", m.name)
            } else {
                format!("this.{}();", m.name)
            };
            let mut role = None;
            let mut timeout = if spec { 30000 } else { 5000 };
            let mut skip = false;
            let mut custom_timeout = false;
            let mut rest = vec![];
            for d in m.decorators.drain(..) {
                if !matches!(
                    d.name.as_str(),
                    "Test" | "Spec" | "BeforeEach" | "AfterEach" | "Skip" | "Timeout"
                ) {
                    rest.push(d);
                    continue;
                }
                if !imports.contains(&d.name) {
                    return Err(format!(
                        "{at}: {} を @naxus/test から import してください",
                        d.name
                    ));
                }
                match (d.name.as_str(), d.args.as_slice()) {
                    ("Skip", []) if !skip => skip = true,
                    ("Timeout", [Expr::Int(n)]) if *n > 0 && !custom_timeout => {
                        custom_timeout = true;
                        timeout = *n as u64
                    }
                    ("Test" | "Spec" | "BeforeEach" | "AfterEach", _) if role.is_none() => {
                        role = Some(d)
                    }
                    _ => return Err(format!("{at}: 不正な @{}", d.name)),
                }
            }
            m.decorators = rest;
            if custom_timeout
                && !role
                    .as_ref()
                    .is_some_and(|d| matches!(d.name.as_str(), "Test" | "Spec"))
            {
                return Err(format!("{at}: @Timeout はケース専用です"));
            }
            if let Some(d) = role {
                if !m.params.is_empty()
                    || !m.type_params.is_empty()
                    || !names.insert(m.name.clone())
                {
                    return Err(format!("{at}: 引数なしの一意なメソッドが必要です"));
                }
                asynchronous |= m.is_async;
                let expected = if m.is_async { "Future<void>" } else { "void" };
                if m.return_type_name.as_ref().is_some_and(|t| t != expected) {
                    return Err(format!("{at}: テストと前後処理の戻り値は {expected} です"));
                }
                m.return_type_name = Some(expected.into());
                match d.name.as_str() {
                    "BeforeEach" if d.args.is_empty() && !skip => {
                        fixtures.insert(m.name.clone());
                        before.push(invoke)
                    }
                    "AfterEach" if d.args.is_empty() && !skip => after.push(invoke),
                    kind if kind == if spec { "Spec" } else { "Test" } => {
                        let label = match &d.args[..] {
                            [] => m.name.clone(),
                            [Expr::String(s)] => s.clone(),
                            _ => return Err(format!("{at}: テスト名には文字列を指定してください")),
                        };
                        cases.push(Case {
                            label,
                            method: m.name.clone(),
                            line,
                            skip,
                            timeout,
                        })
                    }
                    _ => {
                        return Err(format!(
                            "{at}: このファイルでは @{} を使用できません",
                            d.name
                        ));
                    }
                }
            } else if skip {
                return Err(format!("{at}: @Skip にはケースが必要です"));
            }
            transform(&mut m.body, &mut |stmt, span| {
                assertion(
                    stmt,
                    &format!("{}:{}", path.display(), span.line),
                    span,
                    &imports,
                    spec,
                    port.is_some(),
                )
            })?;
        }
        if cases.is_empty() {
            return Err(format!("{}: テストケースがありません", path.display()));
        }
        mocks.configure(cls, &cases, &fixtures, &path)?;
        let mut runner = String::from("class App { ");
        if asynchronous {
            runner.push_str("async ")
        }
        runner.push_str("run() {");
        for (id, case) in cases.iter().enumerate() {
            let m = cls.methods.iter().find(|m| m.name == case.method).unwrap();
            let wait = if m.is_async { "await " } else { "" };
            runner.push_str(&format!(
                "if (nx_test_id() == {id}) {{ {} {wait}this.{}(); {} }}",
                before.join(" "),
                case.method,
                after.join(" ")
            ))
        }
        runner.push_str("return nx_test_status(); } }");
        let FileDecl::Class(harness) = parse_source_file(&runner)
            .map_err(|(_, e)| format!("test runner: {e}"))?
            .decl
        else {
            unreachable!()
        };
        cls.name = "App".into();
        cls.methods.extend(harness.methods);
        Ok(Self {
            path,
            cases,
            spec,
            source,
            port,
            mocks,
            spec_dir: p.root.join("spec"),
        })
    }

    pub fn program(&self) -> Result<Program> {
        let mut program = load_with(&self.path, &mut Harness(self))?;
        let FileDecl::Extern { functions, .. } =
            parse_source_file(include_str!("../../../packages/@naxus/test/test-ffi.nx"))
                .map_err(|(_, e)| e.to_owned())?
                .decl
        else {
            unreachable!()
        };
        program
            .items
            .extend(functions.into_iter().map(TopLevel::Function));
        Ok(program)
    }
}
struct Harness<'a>(&'a Suite);
impl SourceLoader for Harness<'_> {
    fn test_entry(&self) -> Option<&Path> {
        Some(&self.0.path)
    }
    fn load_source(&mut self, path: &Path) -> Result<SourceFile> {
        if path == self.0.path {
            return Ok(self.0.source.clone());
        }
        if self.0.spec
            && !crate::load::is_official_source(&self.0.path, path)
            && !path.starts_with(&self.0.spec_dir)
        {
            return Err(format!(
                "{}: spec から実装を直接 import できません",
                path.display()
            ));
        }
        let mut source = parse(path)?;
        if let FileDecl::Class(c) = &mut source.decl {
            self.0.mocks.replace(c)?;
        }
        Ok(source)
    }
}
