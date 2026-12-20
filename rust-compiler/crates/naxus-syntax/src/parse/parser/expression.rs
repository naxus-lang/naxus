use super::*;

fn precedence(op: &str) -> Option<i32> {
    Some(match op {
        "<" | ">" | "<=" | ">=" | "==" | "!=" => 10,
        "|" => 11,
        "^" => 12,
        "&" => 13,
        "<<" | ">>" => 15,
        "+" | "-" => 20,
        "*" | "/" | "%" => 40,
        _ => return None,
    })
}

impl Parser {
    pub(super) fn word(&self, word: &str) -> bool {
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

    pub(super) fn parse_expr(&mut self) -> Result<Expr, ParseError> {
        self.nested(Self::expr)
    }

    fn expr(&mut self) -> Result<Expr, ParseError> {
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
                    args: vec![lhs, self.nested(Self::parse_assignment)?],
                })
            }
            Expr::Call { ref callee, .. } if matches!(callee.as_str(), "#deref" | "#rawRead") => {
                self.advance();
                Ok(Expr::Call {
                    callee: "#store".into(),
                    args: vec![lhs, self.nested(Self::parse_assignment)?],
                })
            }
            Expr::Variable { name, .. } => {
                self.advance();
                let rhs = self.nested(Self::parse_assignment)?;
                Ok(Expr::Assign {
                    name,
                    value: Box::new(rhs),
                })
            }
            Expr::Index { object, index } => {
                self.advance();
                let value = self.nested(Self::parse_assignment)?;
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
            let Some(prec) = precedence(&op) else {
                break;
            };
            if prec < min_prec {
                break;
            }
            self.advance();
            if shift {
                self.advance();
            }
            self.extend_expression()?;
            let rhs = self.nested(|p| p.parse_binary(prec + 1))?;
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
                self.extend_expression()?;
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
                self.extend_expression()?;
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
                args: vec![self.nested(Self::parse_unary)?],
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
                args: vec![self.nested(Self::parse_unary)?],
            });
        }
        if self.check_op("-") || self.check_op("~") {
            let minus = self.check_op("-");
            self.advance();
            if minus && self.peek_token() == Token::Unsigned(1u64 << 63) {
                self.advance();
                return Ok(Expr::Int(i64::MIN));
            }
            let arg = self.nested(Self::parse_unary)?;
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
            return self.nested(Self::parse_unary);
        }
        self.parse_postfix()
    }
}
