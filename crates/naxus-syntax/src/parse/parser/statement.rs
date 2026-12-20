use super::*;

impl Parser {
    pub(super) fn parse_block(&mut self) -> Result<Block, ParseError> {
        self.nested(Self::block)
    }

    fn block(&mut self) -> Result<Block, ParseError> {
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

    pub(super) fn parse_let_stmt(&mut self) -> Result<Stmt, ParseError> {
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
}
