use super::*;

impl Parser {
    pub(super) fn parse_new_expr(&mut self) -> Result<Expr, ParseError> {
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

    pub(super) fn parse_primary(&mut self) -> Result<Expr, ParseError> {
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
                let normalized = crate::lex::decimal::canonical(&raw)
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

    pub(super) fn parse_struct_lit_fields(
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

    pub(super) fn parse_call_args(&mut self) -> Result<Vec<Expr>, ParseError> {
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
}
