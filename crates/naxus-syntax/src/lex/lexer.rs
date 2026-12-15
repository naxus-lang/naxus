//! TypeScript 風字句解析。

use std::iter::Peekable;
use std::str::Chars;

#[derive(Debug, Clone, PartialEq)]
pub enum Token {
    Import,
    From,
    Function,
    Extern,
    Let,
    New,
    Return,
    If,
    Else,
    For,
    Class,
    Struct,
    Constructor,
    This,
    Private,
    True,
    False,
    Null,
    Ident(String),
    StringLiteral(String),
    Decimal(String),
    Number(f64),
    Int(i64),
    Unsigned(u64),
    Op(String),
    LParen,
    RParen,
    LBrace,
    RBrace,
    Comma,
    Semi,
    Question,
    Colon,
    LBracket,
    RBracket,
    Dot,
    Ellipsis,
    At,
}

#[derive(Debug, Clone, Copy)]
pub struct Span {
    pub line: usize,
    pub col: usize,
}

#[derive(Debug, Clone)]
pub struct SpannedToken {
    pub token: Token,
    pub span: Span,
}

pub struct Lexer<'a> {
    input: &'a str,
    chars: Peekable<Chars<'a>>,
    pos: usize,
    line: usize,
    col: usize,
}

impl<'a> Lexer<'a> {
    pub fn new(input: &'a str) -> Self {
        Self {
            input,
            chars: input.chars().peekable(),
            pos: 0,
            line: 1,
            col: 1,
        }
    }

    pub fn tokenize(self) -> Result<Vec<SpannedToken>, (usize, &'static str)> {
        self.tokenize_with_end()
            .map(|(tokens, _)| tokens)
            .map_err(|(span, msg)| (span.line, msg))
    }

    /// Includes the real EOF after trailing whitespace and comments.
    pub fn tokenize_with_end(self) -> Result<(Vec<SpannedToken>, Span), (Span, &'static str)> {
        self.tokenize_observed(|_, _| {})
    }

    /// Report exclusive UTF-8 end offsets without enlarging every token.
    pub fn tokenize_observed(
        mut self,
        mut observe: impl FnMut(&SpannedToken, usize),
    ) -> Result<(Vec<SpannedToken>, Span), (Span, &'static str)> {
        let mut out = Vec::new();
        while let Some(tok) = self
            .next_token()
            .map_err(|(_, msg)| (self.position(), msg))?
        {
            observe(&tok, self.pos);
            out.push(tok);
        }
        Ok((out, self.position()))
    }

    fn position(&self) -> Span {
        Span {
            line: self.line,
            col: self.col,
        }
    }

    fn next_token(&mut self) -> Result<Option<SpannedToken>, (usize, &'static str)> {
        loop {
            self.skip_space_and_comments()?;
            let ch = match self.chars.peek().copied() {
                Some(c) => c,
                None => return Ok(None),
            };
            let span = Span {
                line: self.line,
                col: self.col,
            };
            let start = self.pos;

            let token = match ch {
                '(' => {
                    self.bump();
                    Token::LParen
                }
                ')' => {
                    self.bump();
                    Token::RParen
                }
                '{' => {
                    self.bump();
                    Token::LBrace
                }
                '}' => {
                    self.bump();
                    Token::RBrace
                }
                ',' => {
                    self.bump();
                    Token::Comma
                }
                ';' => {
                    self.bump();
                    Token::Semi
                }
                '?' => {
                    self.bump();
                    Token::Question
                }
                ':' => {
                    self.bump();
                    Token::Colon
                }
                '[' => {
                    self.bump();
                    Token::LBracket
                }
                ']' => {
                    self.bump();
                    Token::RBracket
                }
                '.' => {
                    self.bump();
                    if self.chars.peek() == Some(&'.') {
                        self.bump();
                        if self.chars.peek() == Some(&'.') {
                            self.bump();
                            Token::Ellipsis
                        } else {
                            return Err((self.line, "未対応の演算子です"));
                        }
                    } else {
                        Token::Dot
                    }
                }
                '@' => {
                    self.bump();
                    Token::At
                }
                '\'' | '"' => self.lex_string(ch)?,
                '0'..='9' => self.lex_number_token(start)?,
                'a'..='z' | 'A'..='Z' | '_' => self.lex_ident(),
                '+' | '-' | '*' | '/' | '=' | '<' | '>' | '!' | '&' | '|' | '^' | '~' | '%' => {
                    self.lex_operator(ch)
                }
                _ => return Err((self.line, "未対応の文字です")),
            };

            return Ok(Some(SpannedToken { token, span }));
        }
    }

    fn lex_operator(&mut self, first: char) -> Token {
        self.bump();
        let second = self.chars.peek().copied();
        let op = match (first, second) {
            ('<', Some('=')) => {
                self.bump();
                "<="
            }
            ('>', Some('=')) => {
                self.bump();
                ">="
            }
            ('=', Some('=')) => {
                self.bump();
                "=="
            }
            ('=', Some('>')) => {
                self.bump();
                "=>"
            }
            ('!', Some('=')) => {
                self.bump();
                "!="
            }
            _ => return Token::Op(first.to_string()),
        };
        Token::Op(op.to_string())
    }

    fn skip_space_and_comments(&mut self) -> Result<(), (usize, &'static str)> {
        loop {
            match self.chars.peek().copied() {
                Some(c) if c.is_whitespace() => {
                    self.bump();
                }
                Some('/') => {
                    let mut peek = self.chars.clone();
                    peek.next();
                    if peek.peek() == Some(&'/') {
                        self.bump();
                        self.bump();
                        while matches!(self.chars.peek(), Some(c) if *c != '\n') {
                            self.bump();
                        }
                    } else {
                        break;
                    }
                }
                _ => break,
            }
        }
        Ok(())
    }

    fn lex_number_token(&mut self, start: usize) -> Result<Token, (usize, &'static str)> {
        if self.input[start..].starts_with("0x") || self.input[start..].starts_with("0b") {
            let radix = if self.input[start..].starts_with("0x") {
                16
            } else {
                2
            };
            while self.pos < start + 2 {
                self.bump();
            }
            while matches!(self.chars.peek(), Some(c) if c.is_digit(radix)) {
                self.bump();
            }
            return self.integer_token(start + 2, radix);
        }
        while matches!(self.chars.peek(), Some(c) if c.is_ascii_digit()) {
            self.bump();
        }
        let fraction = self.chars.peek() == Some(&'.');
        if fraction {
            self.bump();
            while matches!(self.chars.peek(), Some(c) if c.is_ascii_digit()) {
                self.bump();
            }
        }
        if self.chars.peek() == Some(&'m') {
            let raw = &self.input[start..self.pos];
            if raw.ends_with('.') {
                return Err((self.line, "decimal の小数部に数字が必要です"));
            }
            self.bump();
            return Ok(Token::Decimal(raw.into()));
        }
        if fraction {
            let slice = &self.input[start..self.pos];
            let n: f64 = slice.parse().map_err(|_| (self.line, "数値が不正です"))?;
            return Ok(Token::Number(n));
        }
        self.integer_token(start, 10)
    }

    fn integer_token(&self, start: usize, radix: u32) -> Result<Token, (usize, &'static str)> {
        let n = u64::from_str_radix(&self.input[start..self.pos], radix)
            .map_err(|_| (self.line, "整数リテラルが不正か u64 の範囲を超えています"))?;
        Ok(match i64::try_from(n) {
            Ok(s) => Token::Int(s),
            Err(_) => Token::Unsigned(n),
        })
    }

    fn lex_string(&mut self, quote: char) -> Result<Token, (usize, &'static str)> {
        self.bump();
        let start = self.pos;
        while let Some(c) = self.chars.peek().copied() {
            if c == quote {
                let end = self.pos;
                self.bump();
                let content = self.input[start..end].to_string();
                return Ok(Token::StringLiteral(content));
            }
            if c == '\n' {
                return Err((self.line, "文字列が閉じられていません"));
            }
            self.bump();
        }
        Err((self.line, "文字列が閉じられていません"))
    }

    fn lex_ident(&mut self) -> Token {
        let start = self.pos;
        while matches!(
            self.chars.peek(),
            Some(c) if c.is_alphanumeric() || *c == '_'
        ) {
            self.bump();
        }
        let word = &self.input[start..self.pos];
        match word {
            "function" => Token::Function,
            "extern" => Token::Extern,
            "let" => Token::Let,
            "new" => Token::New,
            "return" => Token::Return,
            "if" => Token::If,
            "else" => Token::Else,
            "for" => Token::For,
            "class" => Token::Class,
            "struct" => Token::Struct,
            "constructor" => Token::Constructor,
            "this" => Token::This,
            "import" => Token::Import,
            "from" => Token::From,
            "private" => Token::Private,
            "true" => Token::True,
            "false" => Token::False,
            "null" => Token::Null,
            _ => Token::Ident(word.to_string()),
        }
    }

    fn bump(&mut self) {
        if let Some(c) = self.chars.next() {
            self.pos += c.len_utf8();
            if c == '\n' {
                self.line += 1;
                self.col = 1;
            } else {
                self.col += 1;
            }
        }
    }
}
