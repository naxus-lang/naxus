//! TypeScript / Nest 風構文解析。

use std::collections::HashMap;

use crate::ast::{
    Block, ClassDecl, CtorParam, DeclKind, Decorator, Expr, FieldMap, FileDecl, FunctionAst,
    ImportDecl, MethodDecl, MethodParam, SourceFile, SourceSpan, Stmt, StructDecl, StructField,
    TypeRef,
};
use crate::lexer::{Lexer, SpannedToken, Token};

const CMP_PREC: i32 = 10;
const ADD_PREC: i32 = 20;
const MUL_PREC: i32 = 40;

fn format_type_ref(tr: &TypeRef) -> String {
    if tr.type_args.is_empty() {
        tr.name.clone()
    } else {
        format!("{}<{}>", tr.name, tr.type_args.join(", "))
    }
}

#[derive(Default)]
struct StructInitializer {
    fields: Vec<(String, Expr)>,
    field_map: Option<Box<FieldMap>>,
}

pub struct Parser {
    eof: SourceSpan,
    tokens: Vec<SpannedToken>,
    pos: usize,
    prec: HashMap<String, i32>,
    in_constructor: bool,
    in_namespace: bool,
    unsafe_context: bool,
    constants: Vec<(String, Expr)>,
    in_field_map: bool,
    regions: Vec<String>,
    aliases: HashMap<String, TypeRef>,
    flow: bool,
    arrows: bool,
}

#[derive(Debug, Clone)]
pub struct ParseError {
    pub line: usize,
    pub column: usize,
    pub message: &'static str,
}

impl Parser {
    pub fn new(source: &str) -> Result<Self, ParseError> {
        let (tokens, eof) = Lexer::new(source)
            .tokenize_with_end()
            .map_err(|(span, message)| ParseError {
                line: span.line,
                column: span.col,
                message,
            })?;
        let mut prec = HashMap::new();
        for op in ["+", "-"] {
            prec.insert(op.to_string(), ADD_PREC);
        }
        for (op, level) in [("|", 11), ("^", 12), ("&", 13), ("<<", 15), (">>", 15)] {
            prec.insert(op.to_string(), level);
        }
        for op in ["*", "/", "%"] {
            prec.insert(op.to_string(), MUL_PREC);
        }
        for op in ["<", ">", "<=", ">=", "==", "!="] {
            prec.insert(op.to_string(), CMP_PREC);
        }
        Ok(Self {
            eof: eof.into(),
            tokens,
            pos: 0,
            prec,
            in_constructor: false,
            in_namespace: false,
            unsafe_context: false,
            constants: Vec::new(),
            in_field_map: false,
            regions: Vec::new(),
            aliases: HashMap::new(),
            flow: false,
            arrows: source.contains("=>"),
        })
    }

    /// Only synchronous bindings in still-open blocks offer allocation methods.
    pub fn memory_completion(prefix: &str) -> Option<&'static [&'static str]> {
        let p = Self::new(prefix).ok()?;
        let tokens = &p.tokens;
        let end = tokens.len().checked_sub(1)?;
        if tokens[end].token != Token::Dot {
            return None;
        }
        let Token::Ident(receiver) = &tokens.get(end.checked_sub(1)?)?.token else {
            return None;
        };
        match receiver.as_str() {
            "Http" => {
                return Some(&[
                    "serve",
                    "ok",
                    "created",
                    "json",
                    "noContent",
                    "badRequest",
                    "notFound",
                ]);
            }
            "Sse" => return Some(&["event"]),
            "Task" => {
                return Some(&[
                    "all",
                    "spawn",
                    "run",
                    "yield",
                    "sleep",
                    "race",
                    "allSettled",
                    "readTextAsync",
                    "writeTextAsync",
                    "readLinesAsync",
                    "readSocketAsync",
                    "writeSocketAsync",
                    "listenAsync",
                    "connectAsync",
                    "acceptAsync",
                    "connectTlsAsync",
                    "readBytesAsync",
                    "writeBytesAsync",
                    "acceptTlsAsync",
                    "socketPort",
                    "closeSocket",
                ]);
            }
            "Overflow" => return Some(&["DropOldest", "DropNewest", "Latest", "Wait", "Error"]),
            "Subject" => return Some(&["fixed"]),
            "Observable" => return Some(&["merge", "combineLatest"]),
            "Thread" => return Some(&["scope"]),
            "MemoryOrder" => return Some(&["Relaxed", "Acquire", "Release", "AcqRel", "SeqCst"]),
            "Parallel" => return Some(&["invoke", "forEach", "map", "filter", "sum", "count"]),
            _ => {}
        }
        for types in tokens[..end].windows(3).rev() {
            if matches!(&types[0].token,Token::Ident(name) if name==receiver)
                && types[1].token == Token::Colon
                && let Token::Ident(ty) = &types[2].token
            {
                match ty.as_str() {
                    "HttpOptions" => return Some(&["bind", "limits"]),
                    "HttpsOptions" => return Some(&["tls"]),
                    "WebSocketBinary" => return Some(&["bytes"]),
                    "HttpServer" => return Some(&["listen"]),
                    "WebSocketConnection" => {
                        return Some(&["messages", "send", "binaryMessages", "sendBytes"]);
                    }
                    "HttpRequest" => {
                        return Some(&["method", "path", "query", "headers", "body", "signal"]);
                    }
                    _ => break,
                }
            }
        }
        let mut depth = 0;
        for i in (0..end).rev() {
            match tokens[i].token {
                Token::RBrace => depth += 1,
                Token::LBrace if depth > 0 => depth -= 1,
                Token::Let if depth == 0 => {
                    if let [_, n, _, tail @ ..] = &tokens[i..end]
                        && matches!(&n.token,Token::Ident(n) if n==receiver)
                    {
                        let mut names = tail
                            .iter()
                            .take_while(|t| t.token != Token::Semi)
                            .filter_map(|t| {
                                if let Token::Ident(name) = &t.token {
                                    Some(name.as_str())
                                } else {
                                    None
                                }
                            });
                        let first = names.next();
                        if first == Some("Subscription")
                            || names
                                .clone()
                                .any(|n| matches!(n, "subscribe" | "subscribeAsync"))
                        {
                            return Some(&["unsubscribe", "unsubscribeAsync", "join"]);
                        }
                        if first == Some("Observable") || names.clone().any(|n| n == "asObservable")
                        {
                            return Some(&[
                                "subscribe",
                                "subscribeAsync",
                                "filter",
                                "map",
                                "take",
                                "distinctUntilChanged",
                                "concatMap",
                                "mergeMap",
                                "switchMap",
                                "debounce",
                                "throttle",
                                "toAsyncStream",
                            ]);
                        }
                        if first == Some("Subject") {
                            return Some(&[
                                "asObservable",
                                "subscribe",
                                "subscribeAsync",
                                "next",
                                "nextAsync",
                                "nextFrom",
                                "error",
                                "complete",
                                "map",
                                "filter",
                                "take",
                                "distinctUntilChanged",
                                "concatMap",
                                "mergeMap",
                                "switchMap",
                                "debounce",
                                "throttle",
                                "toAsyncStream",
                            ]);
                        }
                    }
                    if let [_, n, _, new, kind, ..] = &tokens[i..end]
                        && matches!(&n.token,Token::Ident(n) if n==receiver)
                        && new.token == Token::New
                        && let Token::Ident(kind) = &kind.token
                    {
                        match kind.as_str() {
                            "Atomic" => {
                                return Some(&[
                                    "load",
                                    "store",
                                    "exchange",
                                    "compareExchange",
                                    "fetchAdd",
                                    "fetchSub",
                                    "fetchAnd",
                                    "fetchOr",
                                    "fetchXor",
                                ]);
                            }
                            "Channel" => return Some(&["send", "receive", "close"]),
                            "Mutex" => return Some(&["withLock"]),
                            "ThreadPool" => {
                                return Some(&[
                                    "invoke", "forEach", "map", "filter", "sum", "count",
                                ]);
                            }
                            _ => break,
                        }
                    }
                }
                _ => {}
            }
        }
        if receiver == "Fields" {
            return Some(&["count", "name", "kind", "map"]);
        }
        if receiver == "Field" {
            return Some(&["index", "name", "kind", "nullable", "value"]);
        }
        if receiver == "Arena" || receiver == "Pool" {
            return Some(&["with"]);
        }
        let mut frames = vec![];
        for (i, t) in tokens.iter().enumerate() {
            match &t.token {
                Token::RBrace => {
                    frames.pop();
                }
                Token::LBrace => {
                    let mut frame = None;
                    if i >= 6
                        && matches!(&tokens[i-1].token,Token::Op(op) if op=="=>")
                        && matches!(&tokens[i-2].token,Token::Ident(n) if n==receiver)
                    {
                        let start = tokens[..i]
                            .iter()
                            .rposition(|t| {
                                matches!(t.token, Token::LBrace | Token::RBrace | Token::Semi)
                            })
                            .map_or(0, |n| n + 1);
                        if let [a, b, c, ..] = &tokens[start..i]
                            && b.token == Token::Dot
                            && matches!(&c.token,Token::Ident(n) if n=="with"||n=="withFrame"||n=="scope")
                            && let Token::Ident(kind) = &a.token
                        {
                            frame = Some(if matches!(&c.token,Token::Ident(n) if n=="withFrame") {
                                "Arena"
                            } else {
                                kind.as_str()
                            });
                        }
                    }
                    frames.push(frame);
                }
                _ => {}
            }
        }
        match frames.into_iter().rev().flatten().next()? {
            "Thread" => Some(&["spawn", "spawnMut", "spawnOwned"]),
            "Arena" => Some(&["list", "map", "object", "withFrame"]),
            "Pool" => Some(&["insert", "get", "has", "remove"]),
            _ => None,
        }
    }

    /// Resolve a typed reference parameter/local, or a loan of a named typed
    /// variable. Only inspect declarations visible at the unfinished dot.
    pub fn reference_completion(prefix: &str) -> Option<TypeRef> {
        let mut p = Self::new(prefix).ok()?;
        let end = p.tokens.iter().rposition(|t| t.token == Token::Dot)?;
        if !matches!(
            p.tokens.get(end + 1).map(|t| &t.token),
            Some(Token::Ident(_)) | None
        ) || p.tokens.len() > end + 2
        {
            return None;
        }
        let Token::Ident(receiver) = p.tokens.get(end.checked_sub(1)?)?.token.clone() else {
            return None;
        };
        let mut types = HashMap::new();
        let mut scopes = Vec::new();
        for i in 0..end {
            p.pos = i;
            match p.token_at(0)? {
                Token::LBrace => scopes.push(types.clone()),
                Token::RBrace => {
                    types = scopes.pop().unwrap_or_default();
                    if scopes.len() <= 1 {
                        types.clear()
                    }
                }
                Token::Ident(name) if p.token_at(1) == Some(&Token::Colon) => {
                    let name = name.clone();
                    p.pos += 2;
                    if let Ok(tr) = p.parse_type_ref(false) {
                        types.insert(name, tr);
                    }
                }
                Token::Let => {
                    if let Ok(Stmt::Let {
                        name,
                        init: Some(init),
                        ..
                    }) = p.parse_let_stmt()
                    {
                        match init {
                            Expr::New {
                                type_name,
                                type_args,
                                ..
                            } => {
                                types.insert(
                                    name,
                                    TypeRef {
                                        name: type_name,
                                        type_args,
                                    },
                                );
                            }
                            Expr::Call { callee, args }
                                if matches!(callee.as_str(), "#ref" | "#mut") =>
                            {
                                let item = match &args[0] {
                                    Expr::Variable { name, .. } => {
                                        types.get(name).map(format_type_ref)
                                    }
                                    Expr::Index { object, .. } => {
                                        super::super::sem::references::root(object)
                                            .and_then(|n| types.get(n))
                                            .and_then(|t| t.type_args.first().cloned())
                                    }
                                    _ => None,
                                };
                                if let Some(item) = item {
                                    types.insert(
                                        name,
                                        TypeRef {
                                            name: "Ref".into(),
                                            type_args: vec![item],
                                        },
                                    );
                                }
                            }
                            _ => {}
                        }
                    }
                }
                _ => {}
            }
        }
        let tr = types.get(&receiver)?;
        if !matches!(tr.name.as_str(), "Ref" | "MutRef") {
            return Some(tr.clone());
        }
        Self::new(tr.type_args.first()?)
            .ok()?
            .parse_type_ref(false)
            .ok()
    }

    /// Recognize a partially typed offsetOf argument with the normal type parser.
    pub fn offset_completion(prefix: &str) -> Option<TypeRef> {
        let (head, partial) = prefix.rsplit_once('"')?;
        if !partial.chars().all(|c| c.is_alphanumeric() || c == '_') {
            return None;
        }
        let mut parser = Self::new(head).ok()?;
        let i = parser
            .tokens
            .iter()
            .rposition(|t| matches!(&t.token,Token::Ident(s) if s=="offsetOf"))?;
        if i > 0 && parser.tokens[i - 1].token == Token::Dot {
            return None;
        }
        parser.pos = i + 1;
        if !parser.check_op("<") {
            return None;
        }
        parser.advance();
        let tr = parser.parse_type_ref(false).ok()?;
        if !parser.check_op(">") {
            return None;
        }
        parser.advance();
        parser.expect(&Token::LParen, "(").ok()?;
        parser.at_end().then_some(tr)
    }

    pub fn parse_source_file(&mut self) -> Result<SourceFile, ParseError> {
        let mut imports = Vec::new();
        while self.check(&Token::Import) {
            imports.push(self.parse_import()?);
        }
        while self.word("type") {
            self.advance();
            let name = self.expect_ident("型エイリアス名")?;
            self.expect(&Token::Op("=".into()), "=")?;
            let signature = self.parse_type_ref(false)?;
            if !signature.name.starts_with("#fn:") || self.aliases.insert(name, signature).is_some()
            {
                return Err(self.err_here("一意な関数型エイリアスを指定してください"));
            }
            self.expect(&Token::Semi, ";")?;
        }
        let decorators = self.parse_decorators()?;
        // `object` / `namespace` は宣言の先頭でのみキーワードとして扱う。
        let kind = match self.token_at(0) {
            Some(Token::Class) => Some(DeclKind::Class),
            Some(Token::Ident(name)) if name == "object" => Some(DeclKind::Object),
            Some(Token::Ident(name)) if name == "namespace" => Some(DeclKind::Namespace),
            _ => None,
        };
        let decl = if self.check(&Token::Struct)
            || matches!(self.token_at(0),Some(Token::Ident(n)) if n=="view")
        {
            FileDecl::Struct(self.parse_struct_decl(decorators)?)
        } else if decorators.is_empty()
            && matches!(self.token_at(0),Some(Token::Ident(s)) if s=="enum")
        {
            FileDecl::Enum(self.parse_enum_decl()?)
        } else if let Some(kind) = kind {
            FileDecl::Class(self.parse_class_decl(kind, decorators)?)
        } else if self.check(&Token::Extern) {
            self.parse_extern_block(decorators)?
        } else if !decorators.is_empty() {
            return Err(
                self.err_here("デコレータの直後は struct / class / object / namespace が必要です")
            );
        } else if self.check(&Token::Let) {
            return Err(self.err_here("トップレベル let は namespace 内の const に移してください"));
        } else if matches!(self.token_at(0),Some(Token::Ident(s)) if s=="const") {
            return Err(self.err_here("const は namespace 内に宣言してください"));
        } else {
            return Err(self
                .err_here("class / struct / enum / object / namespace / extern の定義が必要です"));
        };
        if !self.at_end() {
            return Err(self.err_here("1 ファイル 1 トップレベル型: 余分な入力があります"));
        }
        Ok(SourceFile {
            imports,
            decl,
            constants: std::mem::take(&mut self.constants),
        })
    }

    fn parse_enum_decl(&mut self) -> Result<StructDecl, ParseError> {
        self.advance();
        let name = self.expect_type_name("enum 名")?;
        self.expect(&Token::LBrace, "{")?;
        let mut variants = Vec::new();
        while !self.check(&Token::RBrace) && !self.at_end() {
            let (variant, span) = self.expect_ident_spanned("enum の選択肢")?;
            let payload = if self.check(&Token::LParen) {
                self.advance();
                let ty = format_type_ref(&self.parse_type_ref(false)?);
                self.expect(&Token::RParen, "enum の選択肢が持てる値は 1 個です")?;
                Some(ty)
            } else {
                None
            };
            self.expect(&Token::Semi, ";")?;
            variants.push(crate::ast::EnumVariant {
                name: variant,
                span,
                payload,
            });
        }
        if variants.is_empty() {
            return Err(self.err_here("enum には選択肢が必要です"));
        }
        self.expect(&Token::RBrace, "}")?;
        Ok(StructDecl {
            is_view: false,
            name,
            variants,
            application: None,
            decorators: vec![],
            type_params: vec![],
            fields: vec![],
        })
    }

    fn parse_struct_decl(&mut self, decorators: Vec<Decorator>) -> Result<StructDecl, ParseError> {
        let is_view = !self.check(&Token::Struct);
        self.advance();
        let name = self.expect_type_name("struct 名")?;
        let type_params = self.parse_type_params()?;
        let mut fields = Vec::new();
        self.expect(&Token::LBrace, "{")?;
        while !self.check(&Token::RBrace) && !self.at_end() {
            if self.check(&Token::Constructor) {
                return Err(self.err_here("struct に constructor は書けません"));
            }
            if self.check(&Token::Ellipsis) {
                fields.push(self.parse_struct_spread()?);
                continue;
            }
            let (field_name, _) =
                self.expect_member_name_spanned("struct にはフィールド宣言のみ書けます")?;
            if field_name == "_" {
                return Err(self.err_here("`_` は展開するフィールドの型にのみ使えます"));
            }
            if self.check(&Token::LParen) {
                return Err(
                    self.err_here("struct はメソッドを持てません（フィールドのみ `名前: 型;`）")
                );
            }
            let nullable = if self.check(&Token::Question) {
                self.advance();
                true
            } else {
                false
            };
            self.expect(&Token::Colon, ":")?;
            let ty = self.parse_type_ref(false)?;
            self.expect(&Token::Semi, ";")?;
            fields.push(StructField {
                name: field_name,
                nullable,
                type_name: ty.name,
                type_args: ty.type_args,
            });
        }
        self.expect(&Token::RBrace, "}")?;
        if fields.is_empty() {
            return Err(self.err_here("struct には 1 個以上のフィールドが必要です"));
        }
        Ok(StructDecl {
            is_view,
            variants: Vec::new(),
            application: None,
            decorators,
            name,
            type_params,
            fields,
        })
    }

    fn parse_struct_spread(&mut self) -> Result<StructField, ParseError> {
        self.advance(); // ...
        let source = self.expect_type_name("`...` の後には展開元の型名が必要です")?;
        let ty = if self.check(&Token::Colon) {
            self.advance();
            self.parse_type_ref(true)?
        } else {
            // `...Row;` は各フィールドの型をそのまま使う。
            TypeRef {
                name: "_".into(),
                type_args: vec![],
            }
        };
        self.expect(
            &Token::Semi,
            "フィールド展開は `...型名;` または `...型名: 型;` です",
        )?;
        Ok(StructField {
            name: format!("...{source}"),
            nullable: false,
            type_name: ty.name,
            type_args: ty.type_args,
        })
    }

    fn parse_type_params(&mut self) -> Result<Vec<String>, ParseError> {
        if !self.check_op("<") {
            return Ok(Vec::new());
        }
        self.advance();
        let mut params = Vec::new();
        loop {
            let name = self.expect_type_name("型パラメータ名")?;
            if params.contains(&name) {
                return Err(self.err_here("型パラメータ名が重複しています"));
            }
            params.push(name);
            if !self.check(&Token::Comma) {
                break;
            }
            self.advance();
        }
        self.expect(
            &Token::Op(">".into()),
            "型パラメータは `>` で閉じてください",
        )?;
        Ok(params)
    }

    fn parse_import(&mut self) -> Result<ImportDecl, ParseError> {
        self.expect(&Token::Import, "import")?;
        let mut names = Vec::new();
        if self.check_op("*") {
            self.advance();
        } else {
            self.expect(&Token::LBrace, "{")?;
            names.push(self.expect_ident("クラス名")?);
            while self.check(&Token::Comma) {
                self.advance();
                names.push(self.expect_ident("クラス名")?);
            }
            self.expect(&Token::RBrace, "}")?;
        }
        self.expect(&Token::From, "from")?;
        let path = self.expect_string("import パス")?;
        self.expect(&Token::Semi, ";")?;
        Ok(ImportDecl { names, path })
    }

    fn parse_class_decl(
        &mut self,
        kind: DeclKind,
        mut decorators: Vec<Decorator>,
    ) -> Result<ClassDecl, ParseError> {
        self.advance(); // class / object / namespace
        let name = self.expect_type_name("宣言名")?;
        let type_params = self.parse_type_params()?;
        self.in_namespace = kind == DeclKind::Namespace;
        let mut instance_fields = Vec::new();
        let mut ctor_params = Vec::new();
        let mut methods = Vec::new();
        self.expect(&Token::LBrace, "{")?;
        while !self.check(&Token::RBrace) && !self.at_end() {
            if self.in_namespace && matches!(self.token_at(0),Some(Token::Ident(s)) if s=="const") {
                self.advance();
                let member = self.expect_ident("定数名")?;
                if self.constants.iter().any(|(key, _)| *key == member) {
                    return Err(self.err_here("namespace の定数が重複しています"));
                }
                if !self.check_op("=") {
                    return Err(self.err_here("const には初期化式が必要です"));
                }
                self.advance();
                let value = self.parse_expr()?;
                self.expect(&Token::Semi, ";")?;
                self.constants.push((member, value));
            } else if self.in_namespace && self.check(&Token::Let) {
                return Err(self.err_here("namespace 内の定数には const を使ってください"));
            } else if self.check(&Token::Constructor) {
                if kind != DeclKind::Class {
                    return Err(self.err_here("constructor は class にのみ書けます"));
                }
                if !ctor_params.is_empty() {
                    return Err(self.err_here("constructor は1つだけです"));
                }
                ctor_params = self.parse_constructor(&mut decorators)?;
            } else if self.check(&Token::Private) {
                if self.in_namespace {
                    return Err(self.err_here("namespace にフィールドは書けません"));
                }
                instance_fields.push(self.parse_instance_field()?);
            } else {
                methods.push(self.parse_method()?);
            }
        }
        self.expect(&Token::RBrace, "}")?;
        Ok(ClassDecl {
            source: None,
            kind,
            name,
            type_params,
            decorators,
            instance_fields,
            ctor_params,
            methods,
        })
    }

    fn parse_instance_field(&mut self) -> Result<crate::ast::ClassField, ParseError> {
        self.expect(&Token::Private, "private")?;
        let (name, _) = self.expect_member_name_spanned("フィールド名")?;
        if self.check_op("=") {
            self.advance();
            let value = self.parse_new_expr()?;
            let Expr::Call { callee, args } = value else {
                return Err(self.err_here("フィールド初期化には new Subject<T>() が必要です"));
            };
            let Some(item) = callee.strip_prefix("#subject:") else {
                return Err(self.err_here("Subject が必要です"));
            };
            let capacity = match args.as_slice() {
                [] => String::new(),
                [Expr::Int(n)] if (1..=65536).contains(n) => format!("@{n}"),
                _ => return Err(self.err_here("アリーナの購読容量は 1〜65536 件です")),
            };
            self.expect(&Token::Semi, ";")?;
            return Ok(crate::ast::ClassField {
                name,
                type_name: format!("Subject<{item}>{capacity}"),
            });
        }
        self.expect(&Token::Colon, ":")?;
        let mut type_name = format_type_ref(&self.parse_type_ref(false)?);
        if type_name.starts_with("NativeHandle<") && self.check(&Token::Question) {
            self.advance();
            type_name.push('?');
        }
        self.expect(&Token::Semi, ";")?;
        Ok(crate::ast::ClassField { name, type_name })
    }

    fn parse_decorators(&mut self) -> Result<Vec<crate::ast::Decorator>, ParseError> {
        let mut decorators = Vec::new();
        while self.check(&Token::At) {
            let span = Some(self.current_span());
            self.advance();
            let name = self.expect_ident("デコレータ名")?;
            let (args, paren) = if self.check(&Token::LParen) {
                self.advance();
                let mut args = Vec::new();
                if !self.check(&Token::RParen) {
                    loop {
                        args.push(self.parse_expr()?);
                        if !self.check(&Token::Comma) {
                            break;
                        }
                        self.advance();
                    }
                }
                self.expect(&Token::RParen, ")")?;
                (args, true)
            } else {
                (Vec::new(), false)
            };
            decorators.push(crate::ast::Decorator {
                name,
                args,
                paren,
                span,
            });
        }
        Ok(decorators)
    }

    fn parse_constructor(
        &mut self,
        decorators: &mut Vec<Decorator>,
    ) -> Result<Vec<CtorParam>, ParseError> {
        self.advance();
        self.expect(&Token::LParen, "(")?;
        let mut params = Vec::new();
        if !self.check(&Token::RParen) {
            loop {
                let attributes = self.parse_decorators()?;
                if self.check(&Token::Private) {
                    self.advance();
                }
                let (name, span) = self.expect_ident_spanned("引数名")?;
                self.expect(&Token::Colon, ":")?;
                let type_name = self.expect_ident("型名")?;
                if !attributes.is_empty() {
                    if attributes.len() != 1
                        || attributes[0].name != "Mock"
                        || !attributes[0].args.is_empty()
                    {
                        return Err(
                            self.err_here("コンストラクタ引数には @Mock() のみ使用できます")
                        );
                    }
                    decorators.push(Decorator {
                        name: "#Mock".into(),
                        paren: true,
                        span: Some(span),
                        args: vec![Expr::String(name.clone())],
                    });
                }
                params.push(CtorParam {
                    name,
                    type_name,
                    span: Some(span),
                });
                if self.check(&Token::Comma) {
                    self.advance();
                    continue;
                }
                break;
            }
        }
        self.expect(&Token::RParen, ")")?;
        self.in_constructor = true;
        self.parse_block()?;
        self.in_constructor = false;
        Ok(params)
    }

    fn parse_method(&mut self) -> Result<MethodDecl, ParseError> {
        let decorators = self.parse_decorators()?;
        let generator =
            self.word("async") && matches!(self.token_at(1), Some(Token::Op(op)) if op=="*");
        let is_async =
            generator || self.word("async") && matches!(self.token_at(1), Some(Token::Ident(_)));
        if is_async {
            self.advance();
        }
        if generator {
            self.advance();
        }
        self.flow = is_async;
        let (name, span) = self.expect_member_name_spanned("メソッド名")?;
        let type_params = self.parse_type_params()?;
        self.expect(&Token::LParen, "(")?;
        let params = self.parse_param_list(false)?;
        self.expect(&Token::RParen, ")")?;
        let return_type_name = if self.check(&Token::Colon) {
            self.advance();
            Some(format_type_ref(&self.parse_type_ref(false)?))
        } else {
            None
        };
        let body = self.parse_block()?;
        if generator
            != return_type_name
                .as_deref()
                .is_some_and(|s| s.starts_with("AsyncStream<"))
        {
            return Err(self.err_here("async * と AsyncStream<T> を一緒に指定してください"));
        }
        Ok(MethodDecl {
            is_async,
            flow: self.flow,
            span: Some(span),
            name,
            type_params,
            decorators,
            params,
            return_type_name,
            body,
        })
    }

    fn parse_extern_block(
        &mut self,
        mut decorators: Vec<Decorator>,
    ) -> Result<FileDecl, ParseError> {
        let mut resources = Vec::new();
        while self.check(&Token::Extern)
            && matches!(self.token_at(1), Some(Token::Ident(s)) if s=="type")
        {
            self.advance();
            self.advance();
            let name = self.expect_type_name("extern type の名前")?;
            self.expect(&Token::Semi, ";")?;
            let [dec] = decorators.as_slice() else {
                return Err(self.err_here("extern type に解放規約を 1 個指定してください"));
            };
            resources.push((name, dec.clone()));
            decorators = self.parse_decorators()?;
        }
        let mut fns = Vec::new();
        while self.check(&Token::Extern) {
            let mut f = self.parse_extern_function()?;
            for d in &decorators {
                match (f.c_abi, d.name.as_str(), d.args.as_slice()) {
                    (true, "BorrowedFrom", [Expr::String(name)]) if f.borrowed_from.is_none() => {
                        f.borrowed_from = Some(name.clone())
                    }
                    (true, "CountedBy", [Expr::String(array), Expr::String(count)])
                        if f.counted_by.is_none() =>
                    {
                        f.counted_by = Some((array.clone(), count.clone()))
                    }
                    _ => {
                        return Err(
                            self.err_here("C 宣言の @BorrowedFrom / @CountedBy の指定が不正です")
                        );
                    }
                }
            }
            fns.push(f);
            decorators = self.parse_decorators()?;
        }
        if !decorators.is_empty() {
            return Err(self.err_here("extern 宣言が必要です"));
        }
        if fns.is_empty() {
            return Err(self.err_here("extern function が 1 個以上必要です"));
        }
        Ok(FileDecl::Extern {
            resources,
            functions: fns,
        })
    }

    fn parse_extern_function(&mut self) -> Result<FunctionAst, ParseError> {
        self.expect(&Token::Extern, "extern")?;
        let c_abi = if let Token::StringLiteral(abi) = self.peek_token() {
            if abi != "C" {
                return Err(self.err_here("未対応の ABI です"));
            }
            self.advance();
            true
        } else {
            false
        };
        self.expect(&Token::Function, "function")?;
        let name = self.expect_ident("関数名")?;
        self.expect(&Token::LParen, "(")?;
        let params = self.parse_param_list(c_abi)?;
        self.expect(&Token::RParen, ")")?;
        let mut return_type_name = if self.check(&Token::Colon) {
            self.advance();
            format_type_ref(&self.parse_type_ref(false)?)
        } else if c_abi {
            return Err(self.err_here("C の戻り型を明示してください"));
        } else {
            "double".to_string()
        };
        if c_abi && self.check(&Token::Question) {
            self.advance();
            return_type_name.push('?');
        }
        self.expect(&Token::Semi, ";")?;
        Ok(FunctionAst {
            c_abi,
            borrowed_from: None,
            counted_by: None,
            name,
            params,
            return_type_name,
            body: None,
            is_extern: true,
        })
    }

    fn parse_param_list(&mut self, explicit: bool) -> Result<Vec<MethodParam>, ParseError> {
        let mut params = Vec::new();
        if self.check(&Token::RParen) {
            return Ok(params);
        }
        loop {
            let is_variadic = if self.check(&Token::Ellipsis) {
                self.advance();
                true
            } else {
                false
            };
            let name = self.expect_ident("仮引数")?;
            let mut type_name = if self.check(&Token::Colon) {
                self.advance();
                format_type_ref(&self.parse_type_ref(false)?)
            } else if explicit {
                return Err(self.err_here("C の引数型を明示してください"));
            } else {
                "double".to_string()
            };
            if self.check(&Token::Question) && !type_name.contains("<?>") {
                self.advance();
                type_name.push('?');
            }
            params.push(MethodParam {
                name,
                type_name,
                is_variadic,
            });
            if is_variadic {
                if self.check(&Token::Comma) {
                    return Err(
                        self.err_here("残余仮引数 `...name: T` は仮引数リストの末尾のみです")
                    );
                }
                break;
            }
            if self.check(&Token::Comma) {
                self.advance();
                continue;
            }
            break;
        }
        Ok(params)
    }

    fn parse_block(&mut self) -> Result<Block, ParseError> {
        self.expect(&Token::LBrace, "{")?;
        let mut stmts = Vec::new();
        let mut spans = Vec::new();
        while !self.check(&Token::RBrace) && !self.at_end() {
            spans.push(self.current_span());
            stmts.push(self.parse_stmt()?);
        }
        self.expect(&Token::RBrace, "}")?;
        Ok(Block { stmts, spans })
    }

    fn parse_match(&mut self) -> Result<Stmt, ParseError> {
        self.advance();
        self.expect(&Token::LParen, "(")?;
        let subject = self.parse_expr()?;
        self.expect(&Token::RParen, ")")?;
        self.expect(&Token::LBrace, "{")?;
        let mut arms = Vec::new();
        while !self.check(&Token::RBrace) && !self.at_end() {
            self.expect(&Token::Dot, "match には .選択肢 を指定してください")?;
            let (variant, span) = self.expect_ident_spanned("選択肢")?;
            let binding = if self.check(&Token::LParen) {
                self.advance();
                let name = self.expect_ident("束縛名または _")?;
                self.expect(&Token::RParen, ")")?;
                Some(name)
            } else {
                None
            };
            if !self.check_op("=>") {
                return Err(self.err_here("=>"));
            }
            self.advance();
            arms.push(crate::ast::MatchArm {
                variant,
                span,
                binding,
                body: self.parse_block()?,
            });
        }
        self.expect(&Token::RBrace, "}")?;
        Ok(Stmt::Match { subject, arms })
    }

    fn starts_match(&self) -> bool {
        if !matches!(self.token_at(0),Some(Token::Ident(s)) if s=="match")
            || self.token_at(1) != Some(&Token::LParen)
        {
            return false;
        }
        let mut depth = 0;
        for (i, t) in self.tokens[self.pos..].iter().enumerate().skip(1) {
            match t.token {
                Token::LParen => depth += 1,
                Token::RParen => {
                    depth -= 1;
                    if depth == 0 {
                        return self.token_at(i + 1) == Some(&Token::LBrace);
                    }
                }
                _ => {}
            }
        }
        false
    }

    fn parse_stmt(&mut self) -> Result<Stmt, ParseError> {
        if self.word("break") && self.token_at(1) == Some(&Token::Semi) {
            self.advance();
            self.advance();
            return Ok(Stmt::Expr(Expr::Call {
                callee: "#stream.break".into(),
                args: vec![],
            }));
        }

        if self.word("yield") && self.token_at(1) != Some(&Token::LParen) {
            self.advance();
            let value = self.parse_expr()?;
            self.expect(&Token::Semi, ";")?;
            return Ok(Stmt::Expr(Expr::Call {
                callee: "#produce".into(),
                args: vec![value],
            }));
        }

        if matches!(self.token_at(0), Some(Token::Ident(n)) if n=="unsafe")
            && self.token_at(1) == Some(&Token::LBrace)
        {
            self.advance();
            let prev = std::mem::replace(&mut self.unsafe_context, true);
            let block = self.parse_block()?;
            self.unsafe_context = prev;
            return Ok(Stmt::Block(block));
        }
        if self.starts_match() {
            return self.parse_match();
        }
        if self.check(&Token::Let) {
            return self.parse_let_stmt();
        }
        if matches!(self.token_at(0), Some(Token::Ident(s)) if s=="throw")
            && matches!(self.token_at(1), Some(Token::New))
        {
            self.advance();
            let expr = self.parse_expr()?;
            self.expect(&Token::Semi, ";")?;
            return Ok(Stmt::Throw(expr));
        }
        if self.check(&Token::Return) {
            self.advance();
            let expr = self.parse_expr()?;
            self.expect(&Token::Semi, ";")?;
            return Ok(Stmt::Return(expr));
        }
        if self.check(&Token::If) {
            return self.parse_if_stmt();
        }
        if self.check(&Token::For) {
            return self.parse_for_stmt();
        }
        if self.check(&Token::LBrace) {
            let b = self.parse_block()?;
            return Ok(Stmt::Block(b));
        }
        if let Token::Ident(owner) = self.peek_token()
            && self.regions.contains(&owner)
            && self.token_at(1) == Some(&Token::Dot)
            && matches!(self.token_at(2),Some(Token::Ident(m)) if m=="withFrame")
            && self.token_at(3) == Some(&Token::LParen)
        {
            self.pos += 4;
            let binding = self.expect_ident("frame の引数名")?;
            self.expect(&Token::Op("=>".into()), "withFrame には => が必要です")?;
            self.regions.push(binding.clone());
            let body = self.parse_block()?;
            self.regions.pop();
            self.expect(&Token::RParen, ")")?;
            self.expect(&Token::Semi, ";")?;
            return Ok(Stmt::WithScope {
                field: owner,
                scope: "#frame".into(),
                binding,
                body,
            });
        }
        if matches!(self.token_at(0), Some(Token::Ident(n)) if n=="Pool")
            && self.token_at(1) == Some(&Token::Dot)
            && matches!(self.token_at(2), Some(Token::Ident(n)) if n=="with")
            && matches!(self.token_at(3),Some(Token::Op(op)) if op=="<")
            && !self.in_constructor
            && !self.in_namespace
        {
            self.pos += 4;
            let ty = self.expect_ident("Pool の要素には struct 名が必要です")?;
            self.expect(&Token::Op(">".into()), ">")?;
            self.expect(&Token::LParen, "(")?;
            let Token::Int(n) = self.peek_token() else {
                return Err(self.err_here("Pool の容量は整数リテラルです"));
            };
            if !(1..=16777216).contains(&n) {
                return Err(self.err_here("Pool の容量は 1〜16777216 です"));
            }
            self.advance();
            self.expect(&Token::Comma, ",")?;
            let binding = self.expect_ident("Pool の引数名")?;
            self.expect(&Token::Op("=>".into()), "Pool.with には => が必要です")?;
            let body = self.parse_block()?;
            self.expect(&Token::RParen, ")")?;
            self.expect(&Token::Semi, ";")?;
            return Ok(Stmt::WithScope {
                field: n.to_string(),
                scope: format!("#pool:{ty}"),
                binding,
                body,
            });
        }
        if matches!(self.token_at(0), Some(Token::Ident(n)) if n=="Arena")
            && self.token_at(1) == Some(&Token::Dot)
            && matches!(self.token_at(2),Some(Token::Ident(n)) if n=="with")
            && (self.token_at(3) == Some(&Token::LParen)
                || matches!(self.token_at(3), Some(Token::Op(op)) if op=="<"))
            && !self.in_constructor
            && !self.in_namespace
        {
            self.pos += 3;
            let scope = if self.check_op("<") {
                self.advance();
                let name = self.expect_ident("アロケータ名")?;
                if !name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_') {
                    return Err(
                        self.err_here("外部アロケータの名前には英数字と _ を使用してください")
                    );
                }
                self.expect(&Token::Op(">".into()), ">")?;
                format!("#arena:{name}")
            } else {
                "#arena".into()
            };
            self.expect(&Token::LParen, "(")?;
            let limit = if let Token::Int(n) = self.peek_token() {
                if n <= 0 {
                    return Err(self.err_here("固定領域には正のバイト数が必要です"));
                }
                self.advance();
                self.expect(&Token::Comma, ",")?;
                n
            } else {
                0
            };
            let scope = if scope == "#arena" && limit > 0 {
                "#fixed".to_string()
            } else {
                scope
            };
            let binding = self.expect_ident("Arena の引数名")?;
            self.expect(&Token::Op("=>".into()), "Arena.with には => が必要です")?;
            self.regions.push(binding.clone());
            let body = self.parse_block()?;
            self.regions.pop();
            self.expect(&Token::RParen, ")")?;
            self.expect(&Token::Semi, ";")?;
            return Ok(Stmt::WithScope {
                field: limit.to_string(),
                scope,
                binding,
                body,
            });
        }
        // A scope callback is a statement, not a first-class function expression.
        if !self.in_namespace
            && self.check(&Token::This)
            && self.token_at(1) == Some(&Token::Dot)
            && matches!(self.token_at(2), Some(Token::Ident(_)))
            && self.token_at(3) == Some(&Token::Dot)
            && matches!(self.token_at(4), Some(Token::Ident(m)) if m == "withScope")
            && matches!(self.token_at(5), Some(Token::Op(op)) if op == "<")
            && matches!(self.token_at(10), Some(Token::Op(op)) if op == "=>")
        {
            if self.in_constructor {
                return Err(self.err_here("constructor の本体で withScope は使えません"));
            }
            self.pos += 2; // this.
            let field = self.expect_ident("AppScope フィールド名")?;
            self.pos += 3; // .withScope<
            let scope = self.expect_ident("withScope の型引数にはスコープの class 名が必要です")?;
            self.expect(&Token::Op(">".into()), "withScope の型引数は 1 個です")?;
            self.expect(&Token::LParen, "(")?;
            let binding = self.expect_ident("withScope コールバックの引数名")?;
            self.expect(
                &Token::Op("=>".into()),
                "withScope のコールバックには `=>` が必要です",
            )?;
            let body = self.parse_block()?;
            self.expect(&Token::RParen, ")")?;
            self.expect(&Token::Semi, ";")?;
            return Ok(Stmt::WithScope {
                field,
                scope,
                binding,
                body,
            });
        }
        let expr = self.parse_expr()?;
        if self.check_op("=") {
            if let Expr::Field { object, field } = expr {
                if matches!(*object, Expr::This) {
                    if self.in_constructor {
                        return Err(
                            self.err_here("constructor の本体でのフィールド代入は未対応です")
                        );
                    }
                    self.advance();
                    let value = self.parse_expr()?;
                    self.expect(&Token::Semi, ";")?;
                    return Ok(Stmt::SetField { field, value });
                }
            }
            return Err(self.err_here("フィールドへの代入は `this.フィールド = 式;` のみです"));
        }
        self.expect(&Token::Semi, ";")?;
        Ok(Stmt::Expr(expr))
    }

    fn expect_type_name(&mut self, what: &'static str) -> Result<String, ParseError> {
        if matches!(self.token_at(0), Some(Token::Ident(name)) if name == "_") {
            return Err(self.err_here("`_` は展開するフィールドの型にのみ使えます"));
        }
        self.expect_ident(what)
    }

    fn parse_type_ref(&mut self, allow_placeholder: bool) -> Result<TypeRef, ParseError> {
        if self.check(&Token::LParen) {
            self.flow = true;
            self.advance();
            let params = self.parse_param_list(true)?;
            self.expect(&Token::RParen, ")")?;
            self.expect(&Token::Op("=>".into()), "関数型の =>")?;
            let ret = format_type_ref(&self.parse_type_ref(false)?);
            let args = params
                .into_iter()
                .map(|p| p.type_name)
                .collect::<Vec<_>>()
                .join("|");
            return Ok(TypeRef {
                name: format!("#fn:{args}->{ret}"),
                type_args: vec![],
            });
        }
        if allow_placeholder && matches!(self.token_at(0), Some(Token::Ident(name)) if name == "_")
        {
            self.advance();
            return Ok(TypeRef {
                name: "_".into(),
                type_args: vec![],
            });
        }
        let mut name = self.expect_type_name("型名")?;
        if let Some(sig) = self.aliases.get(&name) {
            self.flow = true;
            return Ok(sig.clone());
        }
        if name == "i64" {
            name = "int".into();
        }
        let type_args = if name == "Array" && self.check_op("<") {
            self.advance();
            let element = format_type_ref(&self.parse_type_ref(false)?);
            self.expect(&Token::Comma, ",")?;
            let Token::Int(len) = self.peek_token() else {
                return Err(self.err_here("Array の長さは非負の整数リテラルです"));
            };
            self.advance();
            if !self.check_op(">") {
                return Err(self.err_here("Array<T, N> を > で閉じてください"));
            }
            self.advance();
            vec![element, len.to_string()]
        } else if self.check_op("<") {
            self.parse_type_args_after_lt(allow_placeholder)?
        } else {
            Vec::new()
        };
        Ok(TypeRef { name, type_args })
    }

    fn parse_let_stmt(&mut self) -> Result<Stmt, ParseError> {
        self.advance();
        if self.check(&Token::LBracket) || self.check(&Token::LBrace) {
            self.flow = true;
            let array = self.check(&Token::LBracket);
            let end = if array {
                Token::RBracket
            } else {
                Token::RBrace
            };
            self.advance();
            let mut names = vec![];
            loop {
                let n = self.expect_ident("分割代入の変数名")?;
                if names.contains(&n) {
                    return Err(self.err_here("分割代入の名前が重複しています"));
                }
                names.push(n);
                if !self.check(&Token::Comma) {
                    break;
                }
                self.advance();
                if self.check(&end) {
                    break;
                }
            }
            self.expect(&end, "分割代入の閉じ括弧")?;
            self.expect(&Token::Op("=".into()), "=")?;
            let init = self.parse_expr()?;
            self.expect(&Token::Semi, ";")?;
            return Ok(Stmt::Let {
                name: if array { "#array" } else { "#fields" }.into(),
                type_ann: Some(TypeRef {
                    name: "#pattern".into(),
                    type_args: names,
                }),
                init: Some(init),
            });
        }
        let name = self.expect_ident("変数名")?;
        let type_ann = if self.check(&Token::Colon) {
            self.advance();
            Some(self.parse_type_ref(false)?)
        } else {
            None
        };
        let init = if self.check_op("=") {
            self.advance();
            if let Token::Ident(owner) = self.peek_token()
                && self.regions.contains(&owner)
                && self.token_at(1) == Some(&Token::Dot)
                && matches!(self.token_at(2), Some(Token::Ident(n)) if n=="list" || n=="map" || n=="object")
                && matches!(self.token_at(3), Some(Token::Op(op)) if op=="<")
            {
                let span = self.current_span();
                self.pos += 2;
                let kind = self.expect_ident("list または map")?;
                let type_args = self.parse_type_args_after_lt(false)?;
                self.expect(&Token::LParen, "(")?;
                if kind == "object" {
                    let [ty] = type_args.as_slice() else {
                        return Err(self.err_here("object には型引数が 1 個必要です"));
                    };
                    self.expect(&Token::LBrace, "{")?;
                    let fields = if self.check(&Token::RBrace) {
                        vec![]
                    } else {
                        self.parse_struct_lit_fields(false)?.fields
                    };
                    self.expect(&Token::RBrace, "}")?;
                    self.expect(&Token::RParen, ")")?;
                    Some(Expr::New {
                        region: Some((owner, 0)),
                        type_name: ty.clone(),
                        type_args: vec![],
                        entries: vec![],
                        struct_fields: fields,
                        field_map: None,
                        span: Some(span),
                    })
                } else {
                    let capacity = if let Token::Int(n) = self.peek_token() {
                        if n < 0 || kind == "map" {
                            return Err(self.err_here("容量は List の非負の整数です"));
                        }
                        self.advance();
                        n as u64
                    } else {
                        0
                    };
                    self.expect(&Token::RParen, ")")?;
                    Some(Expr::New {
                        region: Some((owner, capacity)),
                        type_name: if kind == "list" { "List" } else { "Map" }.into(),
                        type_args,
                        entries: vec![],
                        struct_fields: vec![],
                        field_map: None,
                        span: Some(span),
                    })
                }
            } else {
                Some(self.parse_expr()?)
            }
        } else {
            None
        };
        if type_ann.is_none() && init.is_none() {
            return Err(self.err_here("let には型注釈または初期化式が必要です"));
        }
        self.expect(&Token::Semi, ";")?;
        Ok(Stmt::Let {
            name,
            type_ann,
            init,
        })
    }

    fn parse_if_stmt(&mut self) -> Result<Stmt, ParseError> {
        self.advance();
        self.expect(&Token::LParen, "(")?;
        let cond = self.parse_expr()?;
        self.expect(&Token::RParen, ")")?;
        let then_branch = self.parse_block()?;
        let else_branch = if self.check(&Token::Else) {
            self.advance();
            Some(self.parse_block()?)
        } else {
            None
        };
        Ok(Stmt::If {
            cond,
            then_branch,
            else_branch,
        })
    }

    fn parse_for_stmt(&mut self) -> Result<Stmt, ParseError> {
        self.advance();
        let stream = self.word("await");
        if stream {
            self.advance();
        }
        if stream || matches!(self.token_at(3),Some(Token::Ident(w)) if w=="of") {
            self.flow = true;
            self.expect(&Token::LParen, "(")?;
            self.expect(&Token::Let, "let")?;
            let name = self.expect_ident("要素名")?;
            if !self.word("of") {
                return Err(self.err_here("of が必要です"));
            }
            self.advance();
            let source = self.parse_expr()?;
            self.expect(&Token::RParen, ")")?;
            let body = self.parse_block()?;
            return Ok(Stmt::For {
                init: Some(Box::new(Stmt::Let {
                    name,
                    type_ann: None,
                    init: Some(Expr::Call {
                        callee: if stream {
                            "#stream".into()
                        } else {
                            "#each".into()
                        },
                        args: vec![source],
                    }),
                })),
                cond: None,
                step: None,
                body,
            });
        }

        self.expect(&Token::LParen, "(")?;
        let init = if self.check(&Token::Semi) {
            self.advance();
            None
        } else if self.check(&Token::Let) {
            let stmt = self.parse_let_stmt()?;
            Some(Box::new(stmt))
        } else {
            let expr = self.parse_expr()?;
            self.expect(&Token::Semi, ";")?;
            Some(Box::new(Stmt::Expr(expr)))
        };
        let cond = if self.check(&Token::Semi) {
            self.advance();
            None
        } else {
            let e = self.parse_expr()?;
            self.expect(&Token::Semi, ";")?;
            Some(e)
        };
        let step = if self.check(&Token::RParen) {
            None
        } else {
            Some(self.parse_expr()?)
        };
        self.expect(&Token::RParen, ")")?;
        let body = self.parse_block()?;
        Ok(Stmt::For {
            init,
            cond,
            step,
            body,
        })
    }

    fn word(&self, word: &str) -> bool {
        matches!(self.token_at(0),Some(Token::Ident(n)) if n==word)
    }

    fn arrow_at(&self, offset: usize) -> bool {
        let mut i = offset;
        match self.token_at(i) {
            Some(Token::Ident(_)) => i += 1,
            Some(Token::LParen) => {
                i += 1;
                while matches!(
                    self.token_at(i),
                    Some(
                        Token::Ident(_)
                            | Token::Colon
                            | Token::Comma
                            | Token::Op(_)
                            | Token::LBrace
                            | Token::RBrace
                            | Token::LBracket
                            | Token::RBracket
                    )
                ) {
                    i += 1;
                }
                if self.token_at(i) != Some(&Token::RParen) {
                    return false;
                }
                i += 1;
            }
            _ => return false,
        }
        matches!(self.token_at(i),Some(Token::Op(s)) if s=="=>")
    }

    fn parse_expr(&mut self) -> Result<Expr, ParseError> {
        if !self.arrows {
            return self.parse_ternary();
        }
        let is_async = self.word("async") && self.arrow_at(1);
        if is_async || self.arrow_at(0) {
            self.flow = true;
            if is_async {
                self.advance();
            }
            let parens = self.check(&Token::LParen);
            if parens {
                self.advance();
            }
            let mut params = Vec::<MethodParam>::new();
            let mut pattern = None;
            if parens && (self.check(&Token::LBrace) || self.check(&Token::LBracket)) {
                let array = self.check(&Token::LBracket);
                let end = if array {
                    Token::RBracket
                } else {
                    Token::RBrace
                };
                self.advance();
                let mut keys = vec![];
                loop {
                    let n = self.expect_ident("分割代入の変数名")?;
                    if keys.contains(&n) {
                        return Err(self.err_here("分割代入の名前が重複しています"));
                    }
                    keys.push(n);
                    if !self.check(&Token::Comma) {
                        break;
                    }
                    self.advance();
                }
                self.expect(&end, "分割代入の閉じ括弧")?;
                params.push(MethodParam {
                    name: "#argument".into(),
                    type_name: String::new(),
                    is_variadic: false,
                });
                pattern = Some(Stmt::Let {
                    name: if array { "#array" } else { "#fields" }.into(),
                    type_ann: Some(TypeRef {
                        name: "#pattern".into(),
                        type_args: keys,
                    }),
                    init: Some(Expr::Variable {
                        name: "#argument".into(),
                        span: None,
                    }),
                });
            } else if !self.check(&Token::RParen) {
                loop {
                    let name = self.expect_ident("アロー関数の引数")?;
                    if params.iter().any(|p| p.name == name) {
                        return Err(self.err_here("引数が重複しています"));
                    }
                    let type_name = if self.check(&Token::Colon) {
                        self.advance();
                        format_type_ref(&self.parse_type_ref(false)?)
                    } else {
                        String::new()
                    };
                    params.push(MethodParam {
                        name,
                        type_name,
                        is_variadic: false,
                    });
                    if !self.check(&Token::Comma) {
                        break;
                    }
                    self.advance();
                }
            }
            if parens {
                self.expect(&Token::RParen, ")")?;
            }
            self.expect(&Token::Op("=>".into()), "=>")?;
            let span = self.current_span();
            let body = if self.check(&Token::LBrace) {
                self.parse_block()?
            } else {
                Block {
                    stmts: vec![Stmt::Return(self.parse_expr()?)],
                    spans: vec![span],
                }
            };
            let mut body = body;
            if let Some(binding) = pattern {
                body.stmts.insert(0, binding);
                body.spans.insert(0, span);
            }
            return Ok(Expr::Arrow {
                params,
                is_async,
                body: Box::new(body),
            });
        }
        self.parse_ternary()
    }

    fn parse_ternary(&mut self) -> Result<Expr, ParseError> {
        let mut cond = self.parse_assignment()?;
        if self.check(&Token::Question) {
            self.advance();
            let then_e = self.parse_expr()?;
            self.expect(&Token::Colon, ":")?;
            let else_e = self.parse_expr()?;
            cond = Expr::Ternary {
                cond: Box::new(cond),
                then_expr: Box::new(then_e),
                else_expr: Box::new(else_e),
            };
        }
        Ok(cond)
    }

    fn parse_assignment(&mut self) -> Result<Expr, ParseError> {
        let lhs = self.parse_binary(0)?;
        if !self.check_op("=") {
            return Ok(lhs);
        }
        match lhs {
            Expr::Field { ref object, .. } if !matches!(object.as_ref(), Expr::This) => {
                self.advance();
                Ok(Expr::Call {
                    callee: "#setField".into(),
                    args: vec![lhs, self.parse_assignment()?],
                })
            }
            Expr::Call { ref callee, .. } if matches!(callee.as_str(), "#deref" | "#rawRead") => {
                self.advance();
                Ok(Expr::Call {
                    callee: "#store".into(),
                    args: vec![lhs, self.parse_assignment()?],
                })
            }
            Expr::Variable { name, .. } => {
                self.advance();
                let rhs = self.parse_assignment()?;
                Ok(Expr::Assign {
                    name,
                    value: Box::new(rhs),
                })
            }
            Expr::Index { object, index } => {
                self.advance();
                let value = self.parse_assignment()?;
                Ok(Expr::IndexAssign {
                    object,
                    index,
                    value: Box::new(value),
                })
            }
            _ => Ok(lhs),
        }
    }

    fn parse_binary(&mut self, min_prec: i32) -> Result<Expr, ParseError> {
        let mut lhs = self.parse_unary()?;
        loop {
            let Token::Op(mut op) = self.peek_token() else {
                break;
            };
            // Pair angle tokens only in expressions. Nested generic types keep
            // their two independent closing brackets.
            let shift = matches!(op.as_str(), "<" | ">")
                && matches!(self.token_at(1),Some(Token::Op(next)) if next==&op);
            let shift = shift && {
                let first = &self.tokens[self.pos].span;
                let second = &self.tokens[self.pos + 1].span;
                first.line == second.line && first.col + 1 == second.col
            };
            if shift {
                op = op.repeat(2);
            }
            let Some(&prec) = self.prec.get(&op) else {
                break;
            };
            if prec < min_prec {
                break;
            }
            self.advance();
            if shift {
                self.advance();
            }
            let rhs = self.parse_binary(prec + 1)?;
            lhs = Expr::Binary {
                op,
                left: Box::new(lhs),
                right: Box::new(rhs),
            };
        }
        Ok(lhs)
    }

    fn parse_postfix(&mut self) -> Result<Expr, ParseError> {
        let mut expr = if self.check(&Token::New) {
            self.parse_new_expr()?
        } else {
            self.parse_primary()?
        };
        loop {
            if self.check(&Token::Dot) {
                self.advance();
                let (field, span) = self.expect_member_name_spanned("フィールド名")?;
                let type_args = if self.at_method_type_args() {
                    self.parse_type_args_after_lt(self.in_field_map)?
                } else {
                    Vec::new()
                };
                if self.check(&Token::LParen) {
                    self.advance();
                    let args = self.parse_call_args()?;
                    self.expect(&Token::RParen, ")")?;
                    expr = Expr::MethodCall {
                        receiver: Box::new(expr),
                        method: field,
                        type_args,
                        args,
                        span: Some(span),
                    };
                } else {
                    expr = Expr::Field {
                        object: Box::new(expr),
                        field,
                    };
                }
                continue;
            }
            if self.check(&Token::LBracket) {
                self.advance();
                let index = self.parse_expr()?;
                self.expect(&Token::RBracket, "]")?;
                expr = Expr::Index {
                    object: Box::new(expr),
                    index: Box::new(index),
                };
                continue;
            }
            break;
        }
        Ok(expr)
    }

    fn parse_unary(&mut self) -> Result<Expr, ParseError> {
        if self.word("await")
            && !matches!(
                self.token_at(1),
                Some(Token::Semi | Token::Dot | Token::Comma | Token::RParen)
            )
        {
            self.flow = true;
            self.advance();
            return Ok(Expr::Call {
                callee: "#await".into(),
                args: vec![self.parse_unary()?],
            });
        }
        if self.check_op("&") || self.check_op("*") {
            let deref = self.check_op("*");
            self.advance();
            let op = if deref {
                if self.unsafe_context {
                    "#rawRead"
                } else {
                    "#deref"
                }
            } else if matches!(self.token_at(0),Some(Token::Ident(n)) if n=="mut") {
                self.advance();
                "#mut"
            } else {
                "#ref"
            };
            return Ok(Expr::Call {
                callee: op.into(),
                args: vec![self.parse_unary()?],
            });
        }
        if self.check_op("-") || self.check_op("~") {
            let minus = self.check_op("-");
            self.advance();
            if minus && self.peek_token() == Token::Unsigned(1u64 << 63) {
                self.advance();
                return Ok(Expr::Int(i64::MIN));
            }
            let arg = self.parse_unary()?;
            if minus {
                if let Expr::Int(n) = arg {
                    return Ok(Expr::Int(n.wrapping_neg()));
                }
                if let Expr::Number(n) = arg {
                    return Ok(Expr::Number(-n));
                }
            }
            return Ok(Expr::Call {
                callee: if minus { "#neg" } else { "#not" }.into(),
                args: vec![arg],
            });
        }
        if self.check_op("+") {
            self.advance();
            return self.parse_unary();
        }
        self.parse_postfix()
    }

    fn parse_new_expr(&mut self) -> Result<Expr, ParseError> {
        let span = self.current_span();
        self.expect(&Token::New, "new")?;
        let ty = self.parse_type_ref(self.in_field_map)?;
        if ty.name == "Subject" && self.check(&Token::LParen) {
            self.flow = true;
            self.advance();
            let mut args = vec![];
            if !self.check(&Token::RParen) {
                let option = self.parse_expr()?;
                let Expr::AnonStructLit { fields } = option else {
                    return Err(self.err_here("{ arena: 件数 } を指定してください"));
                };
                let [(key, value)] = fields.as_slice() else {
                    return Err(self.err_here("arena を指定してください"));
                };
                if key != "arena" {
                    return Err(self.err_here("arena を指定してください"));
                }
                args.push(value.clone());
            }
            self.expect(&Token::RParen, ")")?;
            let [item] = ty.type_args.as_slice() else {
                return Err(self.err_here("Subject<T> には型引数が一つ必要です"));
            };
            return Ok(Expr::Call {
                callee: format!("#subject:{item}"),
                args,
            });
        }
        if ty.name == "AbortController" && self.check(&Token::LParen) {
            self.flow = true;
            self.advance();
            self.expect(&Token::RParen, ")")?;
            return Ok(Expr::Call {
                callee: "#controller".into(),
                args: vec![],
            });
        }
        if matches!(
            ty.name.as_str(),
            "Atomic" | "Mutex" | "Channel" | "ThreadPool"
        ) && self.check(&Token::LParen)
        {
            self.advance();
            let args = self.parse_call_args()?;
            self.expect(&Token::RParen, ")")?;
            return Ok(Expr::Call {
                callee: format!("#new:{}:{}", ty.name, ty.type_args.join(",")),
                args,
            });
        }
        self.expect(&Token::LBrace, "{")?;
        let (entries, init) = if ty.name == "Map" {
            (self.parse_map_init_entries()?, StructInitializer::default())
        } else if matches!(ty.name.as_str(), "Array" | "List") && self.check(&Token::RBrace) {
            (Vec::new(), StructInitializer::default())
        } else {
            (Vec::new(), self.parse_struct_lit_fields(true)?)
        };
        self.expect(&Token::RBrace, "}")?;
        Ok(Expr::New {
            region: None,
            type_name: ty.name,
            type_args: ty.type_args,
            entries,
            struct_fields: init.fields,
            field_map: init.field_map,
            span: Some(span),
        })
    }

    fn parse_type_args_after_lt(
        &mut self,
        allow_placeholder: bool,
    ) -> Result<Vec<String>, ParseError> {
        self.advance(); // <
        let mut args = Vec::new();
        loop {
            if self.check(&Token::Question) {
                self.advance();
                args.push("?".to_string());
            } else {
                args.push(format_type_ref(&self.parse_type_ref(allow_placeholder)?));
            }
            if !self.check(&Token::Comma) {
                break;
            }
            self.advance();
        }
        if !self.check_op(">") {
            return Err(self.err_here("ジェネリクスは `>` で閉じてください"));
        }
        self.advance();
        Ok(args)
    }

    fn parse_map_init_entries(&mut self) -> Result<Vec<(Expr, Expr)>, ParseError> {
        let mut entries = Vec::new();
        if self.check(&Token::RBrace) {
            return Ok(entries);
        }
        loop {
            self.expect(&Token::LParen, "(")?;
            let key = self.parse_expr()?;
            self.expect(&Token::Comma, ",")?;
            let value = self.parse_expr()?;
            self.expect(&Token::RParen, ")")?;
            entries.push((key, value));
            if !self.check(&Token::Comma) {
                break;
            }
            self.advance();
        }
        Ok(entries)
    }

    fn parse_primary(&mut self) -> Result<Expr, ParseError> {
        if self.check(&Token::This) {
            if self.in_namespace {
                return Err(self.err_here("namespace では `this` は使えません"));
            }
            self.advance();
            return Ok(Expr::This);
        }
        match self.peek_token() {
            Token::Number(n) => {
                self.advance();
                Ok(Expr::Number(n))
            }
            Token::Decimal(raw) => {
                self.advance();
                let normalized = crate::sem::decimal::canonical(&raw)
                    .ok_or_else(|| self.err_here("decimal リテラルが不正です"))?;
                Ok(Expr::Call {
                    callee: "#decimal".into(),
                    args: vec![Expr::String(normalized)],
                })
            }
            Token::Unsigned(n) => {
                self.advance();
                Ok(Expr::Call {
                    callee: "u64".into(),
                    args: vec![Expr::Int(n as i64)],
                })
            }
            Token::Int(n) => {
                self.advance();
                Ok(Expr::Int(n))
            }
            Token::True => {
                self.advance();
                Ok(Expr::Bool(true))
            }
            Token::False => {
                self.advance();
                Ok(Expr::Bool(false))
            }
            Token::Null => {
                self.advance();
                Ok(Expr::Null)
            }
            Token::StringLiteral(s) => {
                self.advance();
                Ok(Expr::String(s))
            }
            Token::Ident(name) => {
                if matches!(name.as_str(), "Task" | "Subject") {
                    self.flow = true;
                }
                let span = self.current_span();
                self.advance();
                if self.unsafe_context && name == "ptrCast" && self.at_method_type_args() {
                    let ty = self.parse_type_args_after_lt(false)?;
                    let [dest] = ty.as_slice() else {
                        return Err(self.err_here("ptrCast には型引数が1個必要です"));
                    };
                    self.expect(&Token::LParen, "(")?;
                    let args = self.parse_call_args()?;
                    self.expect(&Token::RParen, ")")?;
                    return Ok(Expr::Call {
                        callee: format!("#ptrCast:{dest}"),
                        args,
                    });
                }
                // Use the existing typed call AST so specialization substitutes T.
                if matches!(name.as_str(), "sizeOf" | "alignOf" | "offsetOf")
                    && self.at_method_type_args()
                {
                    let type_args = self.parse_type_args_after_lt(false)?;
                    self.expect(&Token::LParen, "(")?;
                    let args = self.parse_call_args()?;
                    self.expect(&Token::RParen, ")")?;
                    return Ok(Expr::MethodCall {
                        receiver: Box::new(Expr::Variable {
                            name: "#layout".into(),
                            span: Some(span),
                        }),
                        method: name,
                        type_args,
                        args,
                        span: Some(span),
                    });
                }
                if self.check(&Token::LParen) {
                    self.advance();
                    let args = self.parse_call_args()?;
                    self.expect(&Token::RParen, ")")?;
                    if matches!(name.as_str(), "cCopyBytes" | "cCopyOwned" | "cByteAt")
                        && !self.unsafe_context
                    {
                        return Err(self.err_here("C の領域と長さの保証には unsafe が必要です"));
                    }
                    let callee = if matches!(name.as_str(), "addressOf" | "ptrAdd") {
                        if !self.unsafe_context {
                            return Err(self.err_here("ポインタ演算には unsafe が必要です"));
                        }
                        format!("#{name}")
                    } else {
                        name
                    };
                    Ok(Expr::Call { callee, args })
                } else if self.check(&Token::LBrace) {
                    self.advance();
                    let fields = self.parse_struct_lit_fields(false)?.fields;
                    self.expect(&Token::RBrace, "}")?;
                    Ok(Expr::StructLit {
                        type_name: name,
                        fields,
                    })
                } else {
                    Ok(Expr::Variable {
                        name,
                        span: Some(span),
                    })
                }
            }
            Token::LParen => self.parse_paren_expr(),
            Token::LBrace => {
                self.advance();
                let fields = self.parse_struct_lit_fields(false)?.fields;
                self.expect(&Token::RBrace, "}")?;
                Ok(Expr::AnonStructLit { fields })
            }
            Token::LBracket => {
                self.advance();
                let mut elements = Vec::new();
                if !self.check(&Token::RBracket) {
                    loop {
                        elements.push(self.parse_expr()?);
                        if !self.check(&Token::Comma) {
                            break;
                        }
                        self.advance();
                    }
                }
                self.expect(&Token::RBracket, "]")?;
                Ok(Expr::ArrayLit { elements })
            }
            _ => Err(self.err_here("式を書いてください")),
        }
    }

    fn parse_paren_expr(&mut self) -> Result<Expr, ParseError> {
        self.advance();
        if self.check(&Token::RParen) {
            return Err(self.err_here("空の `()` は使えません"));
        }
        let first = self.parse_expr()?;
        self.expect(&Token::RParen, ")")?;
        Ok(first)
    }

    fn parse_struct_lit_fields(
        &mut self,
        allow_spread: bool,
    ) -> Result<StructInitializer, ParseError> {
        let mut init = StructInitializer::default();
        if self.check(&Token::RBrace) {
            return Err(self.err_here("struct リテラルには少なくとも 1 フィールドが必要です"));
        }
        loop {
            if self.check(&Token::Ellipsis) {
                if !allow_spread {
                    return Err(self.err_here("フィールドの値の展開は `new` でのみ使えます"));
                }
                if init.field_map.is_some() {
                    return Err(self.err_here("`new` のフィールド展開は 1 個だけです"));
                }
                init.field_map = Some(Box::new(self.parse_field_map()?));
            } else {
                let (name, _) = self.expect_member_name_spanned("フィールド名")?;
                let value = if self.check(&Token::Colon) {
                    self.advance();
                    self.parse_expr()?
                } else {
                    Expr::Variable {
                        name: name.clone(),
                        span: None,
                    }
                };
                init.fields.push((name, value));
            }
            if !self.check(&Token::Comma) {
                break;
            }
            self.advance();
            if self.check(&Token::RBrace) {
                break;
            }
        }
        Ok(init)
    }

    fn parse_field_map(&mut self) -> Result<FieldMap, ParseError> {
        self.advance(); // ...
        let source = self.expect_ident("展開元の変数名")?;
        self.expect(
            &Token::Dot,
            "フィールドの展開には `.mapFields(...)` が必要です",
        )?;
        self.expect(&Token::Ident("mapFields".into()), "mapFields")?;
        self.expect(&Token::LParen, "(")?;
        self.expect(
            &Token::LParen,
            "mapFields には `(key, value, index) => 式` が必要です",
        )?;
        let key = self.expect_ident("キーの引数名")?;
        self.expect(&Token::Comma, ",")?;
        let value = self.expect_ident("値の引数名")?;
        self.expect(&Token::Comma, ",")?;
        let index = self.expect_ident("インデックスの引数名")?;
        if key == value || key == index || value == index {
            return Err(self.err_here("mapFields の引数名が重複しています"));
        }
        self.expect(&Token::RParen, ")")?;
        self.expect(
            &Token::Op("=>".into()),
            "mapFields のコールバックには `=>` が必要です",
        )?;
        let outer = self.in_field_map;
        self.in_field_map = true;
        let body = self.parse_expr()?;
        self.in_field_map = outer;
        self.expect(&Token::RParen, ")")?;
        Ok(FieldMap {
            source,
            bindings: [key, value, index],
            body,
        })
    }

    fn parse_call_args(&mut self) -> Result<Vec<Expr>, ParseError> {
        let mut args = Vec::new();
        if self.check(&Token::RParen) {
            return Ok(args);
        }
        loop {
            args.push(self.parse_expr()?);
            if self.check(&Token::Comma) {
                self.advance();
                continue;
            }
            break;
        }
        Ok(args)
    }

    fn peek_token(&self) -> Token {
        self.tokens
            .get(self.pos)
            .map(|t| t.token.clone())
            .unwrap_or(Token::Semi)
    }

    fn token_at(&self, offset: usize) -> Option<&Token> {
        self.tokens.get(self.pos + offset).map(|t| &t.token)
    }

    // `this.count < limit` is a comparison; only `<...>(` starts a generic call.
    fn at_method_type_args(&self) -> bool {
        if !self.check_op("<") {
            return false;
        }
        let mut depth = 1;
        for (i, tok) in self.tokens[self.pos..].iter().enumerate().skip(1) {
            match &tok.token {
                Token::Ident(_) | Token::Question | Token::Comma | Token::Int(_) => {}
                Token::Op(op) if op == "<" => depth += 1,
                Token::Op(op) if op == ">" => {
                    depth -= 1;
                    if depth == 0 {
                        return self.token_at(i + 1) == Some(&Token::LParen);
                    }
                }
                _ => return false,
            }
        }
        false
    }

    fn check(&self, tok: &Token) -> bool {
        if self.at_end() {
            return false;
        }
        match (&self.tokens[self.pos].token, tok) {
            (Token::Ident(a), Token::Ident(b)) => a == b,
            (Token::Number(a), Token::Number(b)) => (a - b).abs() < f64::EPSILON,
            (Token::Int(a), Token::Int(b)) => a == b,
            (Token::Op(a), Token::Op(b)) => a == b,
            (Token::StringLiteral(a), Token::StringLiteral(b)) => a == b,
            (a, b) => {
                std::mem::discriminant(a) == std::mem::discriminant(b)
                    && matches!(
                        (a, b),
                        (Token::Import, Token::Import)
                            | (Token::From, Token::From)
                            | (Token::Function, Token::Function)
                            | (Token::Extern, Token::Extern)
                            | (Token::Let, Token::Let)
                            | (Token::New, Token::New)
                            | (Token::Return, Token::Return)
                            | (Token::If, Token::If)
                            | (Token::Else, Token::Else)
                            | (Token::For, Token::For)
                            | (Token::Class, Token::Class)
                            | (Token::Struct, Token::Struct)
                            | (Token::Constructor, Token::Constructor)
                            | (Token::This, Token::This)
                            | (Token::Private, Token::Private)
                            | (Token::LParen, Token::LParen)
                            | (Token::RParen, Token::RParen)
                            | (Token::LBrace, Token::LBrace)
                            | (Token::RBrace, Token::RBrace)
                            | (Token::LBracket, Token::LBracket)
                            | (Token::RBracket, Token::RBracket)
                            | (Token::Comma, Token::Comma)
                            | (Token::Semi, Token::Semi)
                            | (Token::Question, Token::Question)
                            | (Token::Colon, Token::Colon)
                            | (Token::Dot, Token::Dot)
                            | (Token::Ellipsis, Token::Ellipsis)
                            | (Token::At, Token::At)
                            | (Token::True, Token::True)
                            | (Token::False, Token::False)
                            | (Token::Null, Token::Null)
                    )
            }
        }
    }

    fn advance(&mut self) {
        if !self.at_end() {
            self.pos += 1;
        }
    }

    fn at_end(&self) -> bool {
        self.pos >= self.tokens.len()
    }

    fn expect(&mut self, tok: &Token, what: &'static str) -> Result<(), ParseError> {
        if self.check(tok) {
            self.advance();
            Ok(())
        } else {
            Err(self.err_here(what))
        }
    }

    fn expect_ident(&mut self, what: &'static str) -> Result<String, ParseError> {
        self.expect_ident_spanned(what).map(|(name, _)| name)
    }

    /// `import { x } from '…'` の `from` と衝突するメソッド名（例: `pg.from(...)`）を許可。
    fn expect_member_name_spanned(
        &mut self,
        what: &'static str,
    ) -> Result<(String, SourceSpan), ParseError> {
        if let Token::Ident(name) = self.peek_token() {
            let span = SourceSpan::from(self.tokens[self.pos].span);
            self.advance();
            return Ok((name, span));
        }
        if self.check(&Token::From) {
            let span = SourceSpan::from(self.tokens[self.pos].span);
            self.advance();
            return Ok(("from".to_string(), span));
        }
        Err(self.err_here(what))
    }

    fn expect_ident_spanned(
        &mut self,
        what: &'static str,
    ) -> Result<(String, SourceSpan), ParseError> {
        if let Token::Ident(name) = self.peek_token() {
            let span = SourceSpan::from(self.tokens[self.pos].span);
            self.advance();
            Ok((name, span))
        } else {
            Err(self.err_here(what))
        }
    }

    fn current_span(&self) -> SourceSpan {
        self.tokens
            .get(self.pos)
            .map(|t| SourceSpan::from(t.span))
            .unwrap_or(self.eof)
    }

    fn expect_string(&mut self, what: &'static str) -> Result<String, ParseError> {
        if let Token::StringLiteral(s) = self.peek_token() {
            self.advance();
            Ok(s)
        } else {
            Err(self.err_here(what))
        }
    }

    fn check_op(&self, op: &str) -> bool {
        matches!(self.peek_token(), Token::Op(ref s) if s == op)
    }

    fn err_here(&self, what: &'static str) -> ParseError {
        let SourceSpan { line, column } = self.current_span();
        ParseError {
            line: line as usize,
            column: column as usize,
            message: what,
        }
    }
}

pub fn parse_source_file(source: &str) -> Result<SourceFile, (usize, &'static str)> {
    let mut p = Parser::new(source).map_err(|e| (e.line, e.message))?;
    p.parse_source_file().map_err(|e| (e.line, e.message))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn parse_console_log_in_method() {
        let src = r#"
class Foo {
  run() {
    console.log(1);
    return 1;
  }
}
"#;
        let file = parse_source_file(src).expect("parse");
        assert_eq!(
            match file.decl {
                FileDecl::Class(c) => c.name,
                _ => panic!("expected class"),
            },
            "Foo"
        );
    }

    #[test]
    fn parse_import_and_class() {
        let src = r#"
import { SumService } from './sum-service.nx';
class App {
  constructor(private sum: SumService) {}
  run() { return this.sum.compute(); }
}
"#;
        let file = parse_source_file(src).expect("parse");
        assert_eq!(file.imports.len(), 1);
        assert_eq!(
            match file.decl {
                FileDecl::Class(c) => c.name,
                _ => panic!("expected class"),
            },
            "App"
        );
    }

    #[test]
    fn parse_method_decorator_get() {
        let src = r#"class C {
  constructor() {}
  @Get("/")
  m() {
    return 0;
  }
}"#;
        let file = parse_source_file(src).expect("parse");
        let methods = match file.decl {
            FileDecl::Class(c) => c.methods,
            _ => panic!("expected class"),
        };
        assert_eq!(methods.len(), 1);
        assert_eq!(methods[0].name, "m");
        assert_eq!(methods[0].decorators.len(), 1);
        assert_eq!(methods[0].decorators[0].name, "Get");
        assert!(methods[0].decorators[0].paren);
    }

    #[test]
    fn parse_meta_decorator_on_class() {
        let src = r#"@decorator()
class Get {
  constructor(path: string) {
  }
}"#;
        let file = parse_source_file(src).expect("parse");
        let class = match file.decl {
            FileDecl::Class(c) => c,
            _ => panic!("expected class"),
        };
        assert_eq!(class.decorators.len(), 1);
        assert!(class.decorators[0].paren);
        assert_eq!(class.decorators[0].name, "decorator");
    }

    #[test]
    fn parse_struct_list_and_map_fields() {
        let src = r#"struct Row {
  id: int;
  tags?: List<string>;
  meta?: Map<string, string>;
}"#;
        let file = parse_source_file(src).expect("parse");
        let decl = match file.decl {
            FileDecl::Struct(s) => s,
            _ => panic!("expected struct"),
        };
        assert_eq!(decl.name, "Row");
        assert_eq!(decl.fields.len(), 3);
        assert_eq!(decl.fields[1].type_name, "List");
        assert_eq!(decl.fields[1].type_args, vec!["string"]);
        assert!(decl.fields[1].nullable);
        assert_eq!(decl.fields[2].type_name, "Map");
        assert_eq!(decl.fields[2].type_args, vec!["string", "string"]);
    }

    #[test]
    fn parse_variadic_method_param() {
        let src = r#"class C {
  select(...cols: column): C {
    return this;
  }
}"#;
        parse_source_file(src).expect("parse variadic method");
    }

    #[test]
    fn parse_spread_fields_and_identity() {
        let src = "struct Result<N, R, S> {
            from: N;
            ...R: Tag<N, _>;
            ...S;
        }";
        let FileDecl::Struct(st) = parse_source_file(src).unwrap().decl else {
            panic!()
        };
        assert_eq!(st.fields[0].name, "from");
        assert_eq!(st.fields[0].spread_source(), None);
        let mapped = &st.fields[1];
        assert_eq!(mapped.name, "...R");
        assert_eq!(mapped.spread_source(), Some("R"));
        assert!(!mapped.nullable);
        assert_eq!(mapped.type_name, "Tag");
        assert_eq!(mapped.type_args, ["N", "_"]);
        let identity = &st.fields[2];
        assert_eq!(identity.spread_source(), Some("S"));
        assert_eq!(identity.type_name, "_");
        assert!(identity.type_args.is_empty());

        let src = "struct Tags<R> { ...R: Tag<_>; }";
        let FileDecl::Struct(st) = parse_source_file(src).unwrap().decl else {
            panic!()
        };
        assert_eq!(st.fields[0].type_args, ["_"]);
    }

    #[test]
    fn parse_namespace_field_map() {
        let src = "namespace Factory {
            make<N, R>(name: N, items: Tags<R>): Result<N, R> {
                return new Result<N, R> {
                    from: name,
                    ...items.mapFields((key, _item, index) =>
                        new Tag<N, _> { rank: index }
                    ),
                };
            }
        }";
        let FileDecl::Class(ns) = parse_source_file(src).unwrap().decl else {
            panic!()
        };
        assert_eq!(ns.kind, DeclKind::Namespace);
        let method = &ns.methods[0];
        assert_eq!(method.type_params, ["N", "R"]);
        assert_eq!(method.return_type_name.as_deref(), Some("Result<N, R>"));
        let Stmt::Return(Expr::New {
            struct_fields,
            field_map: Some(map),
            ..
        }) = &method.body.stmts[0]
        else {
            panic!()
        };
        assert_eq!(struct_fields.len(), 1);
        assert_eq!(struct_fields[0].0, "from");
        assert_eq!(map.source, "items");
        assert_eq!(map.bindings, ["key", "_item", "index"]);
        let Expr::New {
            type_args,
            struct_fields,
            field_map: None,
            ..
        } = &map.body
        else {
            panic!()
        };
        assert_eq!(type_args, &["N", "_"]);
        assert!(matches!(&struct_fields[0].1, Expr::Variable { name, .. } if name == "index"));
    }

    #[test]
    fn parse_object_and_nested_generic_methods() {
        let src = "object Cursor<N, R> {
            private data: Pair<N, R>;
            step(...items: Tag<N, ?>): Cursor<N, R> { return this; }
        }";
        let FileDecl::Class(obj) = parse_source_file(src).unwrap().decl else {
            panic!()
        };
        assert_eq!(obj.kind, DeclKind::Object);
        assert_eq!(obj.type_params, ["N", "R"]);
        assert_eq!(obj.instance_fields[0].type_name, "Pair<N, R>");
        assert_eq!(obj.methods[0].params[0].type_name, "Tag<N, ?>");
        assert!(obj.methods[0].params[0].is_variadic);
        assert!(obj.methods[0].type_params.is_empty());

        let src = "class Service {
            from<N, R>(input: Box<Pair<N, R>>) {
                if (this.count < limit) { return this.from<Pair<N, R>, R>(input); }
                return new Box<Pair<N, R>> { data: input };
            }
        }";
        let FileDecl::Class(service) = parse_source_file(src).unwrap().decl else {
            panic!()
        };
        assert_eq!(service.kind, DeclKind::Class);
        let method = &service.methods[0];
        assert_eq!(method.name, "from");
        assert_eq!(method.type_params, ["N", "R"]);
        assert_eq!(method.params[0].type_name, "Box<Pair<N, R>>");
        let Stmt::If {
            cond, then_branch, ..
        } = &method.body.stmts[0]
        else {
            panic!()
        };
        assert!(matches!(cond, Expr::Binary { op, .. } if op == "<"));
        let Stmt::Return(Expr::MethodCall { type_args, .. }) = &then_branch.stmts[0] else {
            panic!()
        };
        assert_eq!(type_args, &["Pair<N, R>", "R"]);
        let Stmt::Return(Expr::New { type_args, .. }) = &method.body.stmts[1] else {
            panic!()
        };
        assert_eq!(type_args, &["Pair<N, R>"]);
    }

    #[test]
    fn reject_invalid_declarations() {
        for src in [
            "object X { constructor() {} }",
            "namespace X { constructor() {} }",
            "namespace X { private x: int; }",
            "namespace X { x: int; }",
            "namespace X { m() { return this; } }",
            "namespace X { m() { this.a.withScope<S>(s => {}); } }",
            "class X { make<?>() {} }",
            "class X { make<T, T>() {} }",
            "class X { make<T<R>>() {} }",
            "struct X<_> { x: int; }",
            "struct X { x: _; }",
            "struct X { x: Box<Pair<int, _>>; }",
            "struct X<T> { ..._; }",
            "struct X<T> { ...: Box<_>; }",
            "struct X<T> { ...T?: Box<_>; }",
            "struct X<T> { ...T: ; }",
            "struct X<T> { ...T: Box<_>; x: Box<_>; }",
            "struct X<T> { ...T: Box<_<T>>; }",
            "struct X<T> { ...T: Box<_; }",
            "struct X<T> { ...T }",
        ] {
            assert!(parse_source_file(src).is_err(), "{src}");
        }
    }

    #[test]
    fn reject_invalid_value_spreads() {
        for expr in [
            "new X<_> { x: 1 }",
            "{ ...xs.mapFields((k, v, i) => i) }",
            "new X { ...xs }",
            "new X { ...xs.map((k, v, i) => i) }",
            "new X { ...xs.mapFields((k, v) => v) }",
            "new X { ...xs.mapFields((k, v, i, j) => i) }",
            "new X { ...xs.mapFields((k, k, i) => i) }",
            "new X { ...xs.mapFields((k, v, i) i) }",
            "new X { ...xs.mapFields((k, v, i) => ) }",
            "new X { ...xs.mapFields((k, v, i) => i), ...ys.mapFields((k, v, i) => i) }",
            "new X { ...xs.mapFields((k, v, i) => i), y: new Y<_> { y: 1 } }",
        ] {
            let src = format!("let x = {expr};");
            assert!(parse_source_file(&src).is_err(), "{src}");
        }
    }
}

#[test]
fn scalar_diagnostics_at_eof_and_after_unicode() {
    for (src, expected) in [
        ("class X {\n // 終\n  ", (3, 3)),
        ("class X {\n a(){return '猫' + ;}}", (2, 19)),
        ("// 猫\n  @☃", (2, 4)),
    ] {
        let e = Parser::new(src)
            .and_then(|mut p| p.parse_source_file())
            .unwrap_err();
        assert_eq!((e.line, e.column), expected);
    }
}
