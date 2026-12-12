//! TypeScript / Nest 風構文解析。

use std::collections::HashMap;

use crate::ast::{
    Block, ClassDecl, CtorParam, Decorator, Expr, FileDecl, FunctionAst, ImportDecl, MethodDecl,
    MethodParam, SourceFile, SourceSpan, StructDecl, StructField, Stmt,
};
use crate::lexer::{Lexer, SpannedToken, Token};

const CMP_PREC: i32 = 10;
const ADD_PREC: i32 = 20;
const MUL_PREC: i32 = 40;

fn format_type_ref(tr: &crate::ast::TypeRef) -> String {
    if tr.type_args.is_empty() {
        tr.name.clone()
    } else {
        format!("{}<{}>", tr.name, tr.type_args.join(", "))
    }
}

pub struct Parser {
    tokens: Vec<SpannedToken>,
    pos: usize,
    prec: HashMap<String, i32>,
    in_constructor: bool,
}

#[derive(Debug, Clone)]
pub struct ParseError {
    pub line: usize,
    pub message: &'static str,
}

impl Parser {
    pub fn new(source: &str) -> Result<Self, ParseError> {
        let tokens = Lexer::new(source)
            .tokenize()
            .map_err(|(line, message)| ParseError { line, message })?;
        let mut prec = HashMap::new();
        for op in ["+", "-"] {
            prec.insert(op.to_string(), ADD_PREC);
        }
        for op in ["*", "/"] {
            prec.insert(op.to_string(), MUL_PREC);
        }
        for op in ["<", ">", "<=", ">=", "==", "!="] {
            prec.insert(op.to_string(), CMP_PREC);
        }
        Ok(Self { tokens, pos: 0, prec, in_constructor: false })
    }

    pub fn parse_source_file(&mut self) -> Result<SourceFile, ParseError> {
        let mut imports = Vec::new();
        while self.check(&Token::Import) {
            imports.push(self.parse_import()?);
        }
        let decl = if self.check(&Token::Struct) {
            FileDecl::Struct(self.parse_struct_decl()?)
        } else if self.check(&Token::At) {
            let decorators = self.parse_decorators()?;
            if self.check(&Token::Struct) {
                FileDecl::Struct(self.parse_struct_decl_prefixed(decorators)?)
            } else if self.check(&Token::Class) {
                FileDecl::Class(self.parse_class_decl_prefixed(decorators)?)
            } else {
                return Err(self.err_here("デコレータの直後は struct または class が必要です"));
            }
        } else if self.check(&Token::Class) {
            FileDecl::Class(self.parse_class_decl()?)
        } else if self.check(&Token::Extern) {
            FileDecl::Extern(self.parse_extern_block()?)
        } else if self.check(&Token::Let) {
            let (name, init) = self.parse_top_level_let()?;
            FileDecl::ModuleLet { name, init }
        } else {
            return Err(self.err_here("class / struct / extern / let の定義が必要です"));
        };
        if !self.at_end() {
            return Err(self.err_here("1 ファイル 1 トップレベル型: 余分な入力があります"));
        }
        Ok(SourceFile { imports, decl })
    }

    fn parse_struct_decl(&mut self) -> Result<StructDecl, ParseError> {
        let decorators = self.parse_decorators()?;
        self.parse_struct_decl_prefixed(decorators)
    }

    fn parse_struct_decl_prefixed(
        &mut self,
        decorators: Vec<Decorator>,
    ) -> Result<StructDecl, ParseError> {
        self.expect(&Token::Struct, "struct")?;
        let name = self.expect_ident("struct 名")?;
        let type_params = if self.check_op("<") {
            self.parse_type_params()?
        } else {
            Vec::new()
        };
        let mut fields = Vec::new();
        self.expect(&Token::LBrace, "{")?;
        while !self.check(&Token::RBrace) && !self.at_end() {
            if self.check(&Token::Constructor) {
                return Err(self.err_here("struct に constructor は書けません"));
            }
            if !matches!(self.peek_token(), Token::Ident(_)) {
                return Err(self.err_here("struct にはフィールド宣言のみ書けます"));
            }
            let field_name = self.expect_ident("フィールド名")?;
            if self.check(&Token::LParen) {
                return Err(self.err_here(
                    "struct はメソッドを持てません（フィールドのみ `名前: 型;`）",
                ));
            }
            let nullable = if self.check(&Token::Question) {
                self.advance();
                true
            } else {
                false
            };
            self.expect(&Token::Colon, ":")?;
            let type_name = self.expect_ident("型名")?;
            let type_args = if self.check_op("<") {
                self.parse_type_args_after_lt()?
            } else {
                Vec::new()
            };
            self.expect(&Token::Semi, ";")?;
            fields.push(StructField {
                name: field_name,
                nullable,
                type_name,
                type_args,
            });
        }
        self.expect(&Token::RBrace, "}")?;
        if fields.is_empty() {
            return Err(self.err_here("struct には 1 個以上のフィールドが必要です"));
        }
        Ok(StructDecl {
            decorators,
            name,
            type_params,
            fields,
        })
    }

    fn parse_type_params(&mut self) -> Result<Vec<String>, ParseError> {
        self.parse_type_args_after_lt()
    }

    fn parse_import(&mut self) -> Result<ImportDecl, ParseError> {
        self.expect(&Token::Import, "import")?;
        self.expect(&Token::LBrace, "{")?;
        let mut names = Vec::new();
        names.push(self.expect_ident("クラス名")?);
        while self.check(&Token::Comma) {
            self.advance();
            names.push(self.expect_ident("クラス名")?);
        }
        self.expect(&Token::RBrace, "}")?;
        self.expect(&Token::From, "from")?;
        let path = self.expect_string("import パス")?;
        self.expect(&Token::Semi, ";")?;
        Ok(ImportDecl { names, path })
    }

    fn parse_class_decl(&mut self) -> Result<ClassDecl, ParseError> {
        let decorators = self.parse_decorators()?;
        self.parse_class_decl_prefixed(decorators)
    }

    fn parse_class_decl_prefixed(
        &mut self,
        decorators: Vec<Decorator>,
    ) -> Result<ClassDecl, ParseError> {
        self.expect(&Token::Class, "class")?;
        let name = self.expect_ident("クラス名")?;
        let type_params = if self.check_op("<") {
            self.parse_type_params()?
        } else {
            Vec::new()
        };
        let mut instance_fields = Vec::new();
        let mut ctor_params = Vec::new();
        let mut methods = Vec::new();
        self.expect(&Token::LBrace, "{")?;
        while !self.check(&Token::RBrace) && !self.at_end() {
            if self.check(&Token::Constructor) {
                if !ctor_params.is_empty() {
                    return Err(self.err_here("constructor は1つだけです"));
                }
                ctor_params = self.parse_constructor()?;
            } else if self.check(&Token::Private) {
                instance_fields.push(self.parse_instance_field()?);
            } else {
                methods.push(self.parse_method()?);
            }
        }
        self.expect(&Token::RBrace, "}")?;
        Ok(ClassDecl {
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
        let name = self.expect_ident("フィールド名")?;
        self.expect(&Token::Colon, ":")?;
        let type_name = self.expect_ident("型名")?;
        self.expect(&Token::Semi, ";")?;
        Ok(crate::ast::ClassField { name, type_name })
    }

    fn parse_top_level_let(&mut self) -> Result<(String, Expr), ParseError> {
        self.expect(&Token::Let, "let")?;
        let name = self.expect_ident("変数名")?;
        if self.check(&Token::Colon) {
            return Err(self.err_here("トップレベル let に型注釈は書けません（init から推論します）"));
        }
        if !self.check_op("=") {
            return Err(self.err_here("トップレベル let には `=` と初期化式が必要です"));
        }
        self.advance();
        let init = self.parse_expr()?;
        self.expect(&Token::Semi, ";")?;
        Ok((name, init))
    }

    fn parse_decorators(&mut self) -> Result<Vec<crate::ast::Decorator>, ParseError> {
        let mut decorators = Vec::new();
        while self.check(&Token::At) {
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
            decorators.push(crate::ast::Decorator { name, args, paren });
        }
        Ok(decorators)
    }

    fn parse_constructor(&mut self) -> Result<Vec<CtorParam>, ParseError> {
        self.advance();
        self.expect(&Token::LParen, "(")?;
        let mut params = Vec::new();
        if !self.check(&Token::RParen) {
            loop {
                if self.check(&Token::Private) {
                    self.advance();
                }
                let name = self.expect_ident("引数名")?;
                self.expect(&Token::Colon, ":")?;
                let type_name = self.expect_ident("型名")?;
                params.push(CtorParam { name, type_name });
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
        let (name, _) = self.expect_member_name_spanned("メソッド名")?;
        self.expect(&Token::LParen, "(")?;
        let params = self.parse_param_list()?;
        self.expect(&Token::RParen, ")")?;
        let return_type_name = if self.check(&Token::Colon) {
            self.advance();
            Some(format_type_ref(&self.parse_type_ref()?))
        } else {
            None
        };
        let body = self.parse_block()?;
        Ok(MethodDecl {
            name,
            decorators,
            params,
            return_type_name,
            body,
        })
    }

    fn parse_extern_block(&mut self) -> Result<Vec<FunctionAst>, ParseError> {
        let mut fns = Vec::new();
        while self.check(&Token::Extern) {
            fns.push(self.parse_extern_function()?);
        }
        if fns.is_empty() {
            return Err(self.err_here("extern function が 1 個以上必要です"));
        }
        Ok(fns)
    }

    fn parse_extern_function(&mut self) -> Result<FunctionAst, ParseError> {
        self.expect(&Token::Extern, "extern")?;
        self.expect(&Token::Function, "function")?;
        let name = self.expect_ident("関数名")?;
        self.expect(&Token::LParen, "(")?;
        let params = self.parse_param_list()?;
        self.expect(&Token::RParen, ")")?;
        let return_type_name = if self.check(&Token::Colon) {
            self.advance();
            self.expect_ident("戻り型")?
        } else {
            "double".to_string()
        };
        self.expect(&Token::Semi, ";")?;
        Ok(FunctionAst {
            name,
            params,
            return_type_name,
            body: None,
            is_extern: true,
        })
    }

    fn parse_param_list(&mut self) -> Result<Vec<MethodParam>, ParseError> {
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
                format_type_ref(&self.parse_type_ref()?)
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
                    return Err(self.err_here("残余仮引数 `...name: T` は仮引数リストの末尾のみです"));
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
        while !self.check(&Token::RBrace) && !self.at_end() {
            stmts.push(self.parse_stmt()?);
        }
        self.expect(&Token::RBrace, "}")?;
        Ok(Block { stmts })
    }

    fn parse_stmt(&mut self) -> Result<Stmt, ParseError> {
        if self.check(&Token::Let) {
            return self.parse_let_stmt();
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
        // A scope callback is a statement, not a first-class function expression.
        if self.check(&Token::This)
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
            self.expect(&Token::Op("=>".into()), "withScope のコールバックには `=>` が必要です")?;
            let body = self.parse_block()?;
            self.expect(&Token::RParen, ")")?;
            self.expect(&Token::Semi, ";")?;
            return Ok(Stmt::WithScope { field, scope, binding, body });
        }
        let expr = self.parse_expr()?;
        if self.check_op("=") {
            if let Expr::Field { object, field } = expr {
                if matches!(*object, Expr::This) {
                    if self.in_constructor {
                        return Err(self.err_here("constructor の本体でのフィールド代入は未対応です"));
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

    fn parse_type_ref(&mut self) -> Result<crate::ast::TypeRef, ParseError> {
        let name = self.expect_ident("型名")?;
        let type_args = if self.check_op("<") {
            self.parse_type_args_after_lt()?
        } else {
            Vec::new()
        };
        Ok(crate::ast::TypeRef { name, type_args })
    }

    fn parse_let_stmt(&mut self) -> Result<Stmt, ParseError> {
        self.advance();
        let name = self.expect_ident("変数名")?;
        let type_ann = if self.check(&Token::Colon) {
            self.advance();
            Some(self.parse_type_ref()?)
        } else {
            None
        };
        let init = if self.check_op("=") {
            self.advance();
            Some(self.parse_expr()?)
        } else {
            None
        };
        if type_ann.is_none() && init.is_none() {
            return Err(self.err_here("let には型注釈または初期化式が必要です"));
        }
        self.expect(&Token::Semi, ";")?;
        Ok(Stmt::Let { name, type_ann, init })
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

    fn parse_expr(&mut self) -> Result<Expr, ParseError> {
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
        if let Expr::Variable { name, .. } = &lhs {
            if self.check_op("=") {
                self.advance();
                let rhs = self.parse_assignment()?;
                return Ok(Expr::Assign {
                    name: name.clone(),
                    value: Box::new(rhs),
                });
            }
        }
        Ok(lhs)
    }

    fn parse_binary(&mut self, min_prec: i32) -> Result<Expr, ParseError> {
        let mut lhs = self.parse_postfix()?;
        loop {
            let prec = self.infix_prec();
            if prec <= 0 || prec < min_prec {
                break;
            }
            let op = match self.peek_token() {
                Token::Op(s) => s,
                _ => break,
            };
            self.advance();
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
        let mut expr = self.parse_unary()?;
        loop {
            if self.check(&Token::Dot) {
                self.advance();
                let (field, span) = self.expect_member_name_spanned("フィールド名")?;
                let type_args = if self.at_method_type_args() {
                    self.parse_type_args_after_lt()?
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
        if self.check_op("-") {
            self.advance();
            let o = self.parse_unary()?;
            return Ok(Expr::Binary {
                op: "-".to_string(),
                left: Box::new(Expr::Number(0.0)),
                right: Box::new(o),
            });
        }
        if self.check_op("+") {
            self.advance();
            return self.parse_unary();
        }
        if self.check(&Token::New) {
            return self.parse_new_expr();
        }
        self.parse_primary()
    }

    fn parse_new_expr(&mut self) -> Result<Expr, ParseError> {
        let span = self.current_span();
        self.expect(&Token::New, "new")?;
        let type_name = self.expect_ident("型名")?;
        let type_args = if self.check_op("<") {
            self.parse_type_args_after_lt()?
        } else {
            Vec::new()
        };
        self.expect(&Token::LBrace, "{")?;
        let (entries, struct_fields) = if type_name == "Map" {
            (self.parse_map_init_entries()?, Vec::new())
        } else {
            (Vec::new(), self.parse_struct_lit_fields()?)
        };
        self.expect(&Token::RBrace, "}")?;
        Ok(Expr::New {
            type_name,
            type_args,
            entries,
            struct_fields,
            span: Some(span),
        })
    }

    fn parse_type_args_after_lt(&mut self) -> Result<Vec<String>, ParseError> {
        self.advance(); // <
        let mut args = Vec::new();
        if self.check(&Token::Question) {
            self.advance();
            args.push("?".to_string());
        } else {
            args.push(self.expect_ident("型引数")?);
        }
        while self.check(&Token::Comma) {
            self.advance();
            if self.check(&Token::Question) {
                self.advance();
                args.push("?".to_string());
            } else {
                args.push(self.expect_ident("型引数")?);
            }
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
            self.advance();
            return Ok(Expr::This);
        }
        match self.peek_token() {
            Token::Number(n) => {
                self.advance();
                Ok(Expr::Number(n))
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
                let span = self.current_span();
                self.advance();
                if self.check(&Token::LParen) {
                    self.advance();
                    let args = self.parse_call_args()?;
                    self.expect(&Token::RParen, ")")?;
                    Ok(Expr::Call { callee: name, args })
                } else if self.check(&Token::LBrace) {
                    self.advance();
                    let fields = self.parse_struct_lit_fields()?;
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
                let fields = self.parse_struct_lit_fields()?;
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
        if self.check(&Token::Comma) {
            let mut elements = vec![first];
            while self.check(&Token::Comma) {
                self.advance();
                if self.check(&Token::RParen) {
                    return Err(self.err_here("タプルは `,` のあとに式が必要です"));
                }
                elements.push(self.parse_expr()?);
            }
            self.expect(&Token::RParen, ")")?;
            if elements.len() < 2 {
                return Err(self.err_here("タプルは 2 要素以上必要です（`(` 式 `,` 式 `)`）"));
            }
            return Ok(Expr::TupleLit { elements });
        }
        self.expect(&Token::RParen, ")")?;
        Ok(first)
    }

    fn parse_struct_lit_fields(&mut self) -> Result<Vec<(String, Expr)>, ParseError> {
        let mut fields = Vec::new();
        if self.check(&Token::RBrace) {
            return Err(self.err_here("struct リテラルには少なくとも 1 フィールドが必要です"));
        }
        loop {
            let name = self.expect_ident("フィールド名")?;
            self.expect(&Token::Colon, ":")?;
            let value = self.parse_expr()?;
            fields.push((name, value));
            if !self.check(&Token::Comma) {
                break;
            }
            self.advance();
            if self.check(&Token::RBrace) {
                break;
            }
        }
        Ok(fields)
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

    fn infix_prec(&self) -> i32 {
        match self.peek_token() {
            Token::Op(op) => *self.prec.get(&op).unwrap_or(&0),
            _ => -1,
        }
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
        let mut i = 1;
        while matches!(self.token_at(i), Some(Token::Ident(_) | Token::Question | Token::Comma)) {
            i += 1;
        }
        matches!(self.token_at(i), Some(Token::Op(op)) if op == ">")
            && self.token_at(i + 1) == Some(&Token::LParen)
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
            (a, b) => std::mem::discriminant(a) == std::mem::discriminant(b)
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
                ),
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

    fn expect_ident_spanned(&mut self, what: &'static str) -> Result<(String, SourceSpan), ParseError> {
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
            .unwrap_or(SourceSpan {
                line: 1,
                column: 1,
            })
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
        let line = self.tokens.get(self.pos).map(|t| t.span.line).unwrap_or(1);
        ParseError {
            line,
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
        assert_eq!(match file.decl {
            FileDecl::Class(c) => c.name,
            _ => panic!("expected class"),
        }, "Foo");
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
        assert_eq!(match file.decl {
            FileDecl::Class(c) => c.name,
            _ => panic!("expected class"),
        }, "App");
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
        assert_eq!(
            decl.fields[2].type_args,
            vec!["string", "string"]
        );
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
}