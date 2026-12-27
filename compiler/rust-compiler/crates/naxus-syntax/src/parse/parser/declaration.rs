use super::*;

impl Parser {
    pub(super) fn parse_enum_decl(&mut self) -> Result<StructDecl, ParseError> {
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

    pub(super) fn parse_struct_decl(
        &mut self,
        decorators: Vec<Decorator>,
    ) -> Result<StructDecl, ParseError> {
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

    pub(super) fn parse_import(&mut self) -> Result<ImportDecl, ParseError> {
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

    pub(super) fn parse_class_decl(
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

    pub(super) fn parse_decorators(&mut self) -> Result<Vec<crate::ast::Decorator>, ParseError> {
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

    pub(super) fn parse_extern_block(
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
        let mut transfers = Vec::new();
        while self.check(&Token::Extern) {
            let mut f = self.parse_extern_function()?;
            // ADR 0067. Rust can read a shared declaration file, but cannot
            // lower a transfer as a normal borrowed C call (different ABI).
            if let [d] = decorators.as_slice()
                && f.c_abi
                && matches!(d.name.as_str(), "TakeOrOpen" | "Store")
                && matches!(d.args.as_slice(), [Expr::String(target)] if !target.is_empty())
            {
                transfers.push((f, d.clone()));
                decorators = self.parse_decorators()?;
                continue;
            }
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
            transfers,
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

    pub(super) fn parse_param_list(
        &mut self,
        explicit: bool,
    ) -> Result<Vec<MethodParam>, ParseError> {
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
}
