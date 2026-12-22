use super::*;

impl Parser {
    pub(super) fn parse_type_params(&mut self) -> Result<Vec<String>, ParseError> {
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

    pub(super) fn expect_type_name(&mut self, what: &'static str) -> Result<String, ParseError> {
        if matches!(self.token_at(0), Some(Token::Ident(name)) if name == "_") {
            return Err(self.err_here("`_` は展開するフィールドの型にのみ使えます"));
        }
        self.expect_ident(what)
    }

    pub(super) fn parse_type_ref(
        &mut self,
        allow_placeholder: bool,
    ) -> Result<TypeRef, ParseError> {
        self.nested(|p| p.type_ref(allow_placeholder))
    }

    fn type_ref(&mut self, allow_placeholder: bool) -> Result<TypeRef, ParseError> {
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

    pub(super) fn parse_type_args_after_lt(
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
}
