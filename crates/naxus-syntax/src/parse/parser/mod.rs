//! TypeScript / Nest 風構文解析。

mod completion;
mod declaration;
mod expression;
mod primary;
mod statement;
mod types;

use std::collections::HashMap;

use crate::ast::{
    Block, ClassDecl, CtorParam, DeclKind, Decorator, Expr, FieldMap, FileDecl, FunctionAst,
    ImportDecl, MethodDecl, MethodParam, SourceFile, SourceSpan, Stmt, StructDecl, StructField,
    TypeRef,
};
use crate::lexer::{Lexer, SpannedToken, Token};

// Bound both recursive descent and the tree built by iterative operators.
// Checking only delimiters misses a.b().c() and long left-associative sums.
const MAX_DEPTH: usize = 160;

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
    depth: usize,
    height: usize,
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
        Ok(Self {
            eof: eof.into(),
            tokens,
            pos: 0,
            depth: 0,
            height: 0,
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

    // Siblings share the maximum child height, never the sum. Restore the
    // parent state even on failure (completion also parses partial input).
    fn nested<T: Send>(
        &mut self,
        parse: impl FnOnce(&mut Self) -> Result<T, ParseError> + Send,
    ) -> Result<T, ParseError> {
        self.check_depth(1)?;
        let previous = std::mem::take(&mut self.height);
        self.depth += 1;
        // Debug builds have large, unoptimized recursive frames. A client
        // such as a Rust test can supply just a 2 MiB thread stack. Run the
        // deep tail on the same stack size as the parallel loader.
        let result = if cfg!(debug_assertions) && self.depth == 32 {
            std::thread::scope(|scope| {
                let error = self.err_here("構文解析のスタックを確保できません");
                let task = std::thread::Builder::new()
                    .stack_size(8 * 1024 * 1024)
                    .spawn_scoped(scope, || parse(self))
                    .map_err(|_| error)?;
                task.join()
                    .unwrap_or_else(|panic| std::panic::resume_unwind(panic))
            })
        } else {
            parse(self)
        };
        self.depth -= 1;
        self.height = previous.max(1 + self.height);
        result
    }

    fn extend_expression(&mut self) -> Result<(), ParseError> {
        self.check_depth(self.height + 1)?;
        self.height += 1;
        Ok(())
    }

    fn check_depth(&self, extra: usize) -> Result<(), ParseError> {
        if self.depth + extra > MAX_DEPTH {
            return Err(self.err_here("構文の入れ子が深すぎます"));
        }
        Ok(())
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
#[path = "parser.test.rs"]
mod tests;
