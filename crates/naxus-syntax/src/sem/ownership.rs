//! 所有権の検査と、値の移動・複製・解放に使う計画。

use std::collections::HashSet;

use crate::ast::Expr;
use crate::diagnostic::Diagnostic;
use crate::sem::object::{borrowed_chain_root, runtime_object};
use crate::sem::types::{MethodTypes, ValType, infer_expr};

/// 子ブロックには複製を渡す。外に持ち出すのは継続する経路のムーブだけ。
#[derive(Clone, Default)]
pub(super) struct Ownership {
    pub moved: HashSet<String>,
    loans: Vec<super::references::Loan>,
    without_initializer: HashSet<String>,
    borrowed: HashSet<String>,
    region_values: HashSet<String>,
    pattern_loans: HashSet<String>,
    // 借用先がスコープを抜けるまで、所有元を短いスコープへ移せない。
    borrowed_owners: HashSet<String>,
}

fn is_non_copy_type(ty: &ValType) -> bool {
    match ty {
        ValType::Struct(_)
        | ValType::Object(_)
        | ValType::MapInstance { .. }
        | ValType::ListInstance { .. } => true,
        ValType::Nullable(inner) => is_non_copy_type(inner),
        _ => false,
    }
}

impl Ownership {
    pub fn pin_region(&mut self, name: &str) {
        self.region_values.insert(name.to_owned());
    }
    pub fn check_access(
        &mut self,
        expr: &Expr,
        types: &mut MethodTypes<'_>,
    ) -> Result<(), Diagnostic> {
        let count = self.loans.len();
        super::references::Access {
            loans: &mut self.loans,
            types,
            without_initializer: &self.without_initializer,
            borrowed: &self.borrowed,
            owners: &self.borrowed_owners,
        }
        .visit(expr, false)?;
        self.loans.truncate(count);
        Ok(())
    }
    pub fn borrows_receiver(&self) -> bool {
        self.loans.iter().any(|l| l.owner == "this")
    }
    pub fn has_loans(&self) -> bool {
        !self.loans.is_empty()
    }
    // Loan edges always point to earlier bindings. One reverse pass
    // retains the complete dependency chain of a returned borrow or view.
    pub fn expire(&mut self, live: &super::liveness::Live) {
        if self.loans.is_empty() {
            return;
        }
        let mut needed = self.borrowed_owners.clone();
        for l in self.loans.iter().rev() {
            if live.contains(&l.holder) || needed.contains(&l.holder) {
                needed.insert(l.owner.clone());
            }
        }
        self.loans
            .retain(|l| live.contains(&l.holder) || needed.contains(&l.holder));
    }
    pub fn keep_reference(
        &mut self,
        name: &str,
        init: Option<&Expr>,
        types: &mut MethodTypes<'_>,
        ty: &ValType,
    ) -> Result<(), Diagnostic> {
        let e = init.ok_or_else(|| Diagnostic::new("参照・view には初期化式が必要です"))?;
        if matches!(e, Expr::Variable { .. }) && !matches!(ty, ValType::Slice(_))
            || matches!(ty, ValType::View(_)) && !matches!(e, Expr::New { .. })
        {
            return Err(Diagnostic::new(
                "参照・view の初期化には借用式、参照返却、view の構築が必要です",
            ));
        }
        let mut loans = super::references::sources(e, types, ty)?;
        for l in &mut loans {
            l.holder = name.into()
        }
        self.loans.extend(loans);
        Ok(())
    }
    pub fn return_reference(
        &self,
        e: &Expr,
        types: &mut MethodTypes<'_>,
        ty: &ValType,
    ) -> Result<(), Diagnostic> {
        let mut roots: HashSet<_> = super::references::sources(e, types, ty)?
            .into_iter()
            .map(|l| l.owner)
            .collect();
        for l in self.loans.iter().rev() {
            if roots.contains(&l.holder) {
                roots.insert(l.owner.clone());
            }
        }
        for n in &roots {
            if matches!(types.params.get(n), Some(ValType::MutRef(_)))
                || matches!(types.params.get(n), Some(ValType::Ref(_)))
                    && matches!(ty, ValType::Ref(_))
            {
                continue;
            }
            if matches!(
                types.locals.get(n),
                Some(ValType::Ref(_) | ValType::MutRef(_))
            ) && self.loans.iter().any(|l| &l.holder == n)
            {
                continue;
            }
            return Err(Diagnostic::new(format!(
                "参照返却の元は明示的な参照引数に限定されます: {n}"
            )));
        }
        Ok(())
    }
    pub fn match_subject(&mut self, subject: &Expr, binding: Option<&str>) {
        self.borrow_source(subject);
        if let Some(name) = binding {
            self.borrowed.insert(name.into());
            self.pattern_loans.insert(name.into());
        }
    }

    fn pattern_source<'a>(&self, mut expr: &'a Expr) -> Option<&'a str> {
        while let Expr::Field { object, .. } = expr {
            expr = object;
        }
        match expr {
            Expr::Variable { name, .. } if self.pattern_loans.contains(name) => Some(name),
            Expr::Ternary {
                then_expr,
                else_expr,
                ..
            } => self
                .pattern_source(then_expr)
                .or_else(|| self.pattern_source(else_expr)),
            _ => None,
        }
    }

    fn check_storage(&self, value: &Expr, ty: &ValType) -> Result<(), Diagnostic> {
        if is_non_copy_type(ty)
            && let Some(name) = self.pattern_source(value)
        {
            return Err(Diagnostic::new(format!(
                "match で借用した {name} を所有フィールドに格納できません"
            )));
        }
        Ok(())
    }

    /// クエリの中間式を単独で型推論せずに、全ての部分式の使用を検査する。
    pub fn check_uses(
        &mut self,
        expr: &Expr,
        types: &mut MethodTypes<'_>,
        where_at: &str,
    ) -> Result<(), Diagnostic> {
        let mut check = |e: &Expr| self.check_uses(e, types, where_at);
        match expr {
            Expr::Arrow { .. } => {
                return Err(err(where_at, "並行処理 API 以外でアロー関数は使えません"));
            }
            Expr::Variable { name, span } => {
                if self.moved.contains(name) {
                    return Err(span_diag(
                        span,
                        format!("変数 `{name}` は所有権が移動済みのため参照できません"),
                    ));
                }
            }
            Expr::Variant { args, .. } => {
                for arg in args.iter().flatten() {
                    self.check_uses(arg, types, where_at)?;
                    if self.pattern_source(arg).is_some() {
                        self.check_storage(arg, &infer_expr(types, arg, where_at)?)?;
                    }
                }
            }
            Expr::Assign { name, value } => {
                if self.pattern_loans.contains(name) {
                    return Err(err(where_at, "match の束縛には再代入できません"));
                }
                self.check_uses(value, types, where_at)?;
                if matches!(
                    types.locals.get(name),
                    Some(ValType::Slice(_) | ValType::Array { .. })
                ) {
                    return Err(err(where_at, "Array と Slice の再代入はできません"));
                }
                if types.locals.get(name).is_some_and(is_non_copy_type) {
                    return Err(err(
                        where_at,
                        format!("非コピー型の変数 `{name}` には再代入できません"),
                    ));
                }
            }
            Expr::Binary { left, right, .. } => {
                check(left)?;
                check(right)?;
            }
            Expr::Ternary {
                cond,
                then_expr,
                else_expr,
            } => {
                check(cond)?;
                check(then_expr)?;
                check(else_expr)?;
            }
            Expr::Call { args, .. } | Expr::MethodCall { args, .. } => {
                if let Expr::MethodCall { receiver, .. } = expr {
                    check(receiver)?;
                }
                args.iter().try_for_each(check)?;
            }
            Expr::Field { object, .. } => check(object)?,
            Expr::Index { object, index } => {
                check(object)?;
                check(index)?;
            }
            Expr::IndexAssign {
                object,
                index,
                value,
            } => {
                check(object)?;
                check(index)?;
                check(value)?;
                if let Expr::Variable { name, .. } = object.as_ref() {
                    if self.borrowed_owners.contains(name)
                        && matches!(types.locals.get(name), Some(ValType::Array { .. }))
                    {
                        return Err(err(
                            where_at,
                            format!("Slice が借用中の配列 {name} は変更できません"),
                        ));
                    }
                }
            }
            Expr::StructLit { fields, .. }
            | Expr::AnonStructLit { fields }
            | Expr::New {
                struct_fields: fields,
                ..
            } => {
                if let Expr::New { entries, .. } = expr {
                    for (key, value) in entries {
                        check(key)?;
                        check(value)?;
                    }
                }
                let into_object = matches!(
                    expr,
                    Expr::New { type_name, .. } if runtime_object(types.di, type_name).is_some()
                );
                for (field, value) in fields {
                    self.check_uses(value, types, where_at)?;
                    if matches!(value, Expr::Null) {
                        continue;
                    }
                    // The initializer checker alone admits direct handle acquisition.
                    // There is no local owner to move in this case.
                    if into_object
                        && let Expr::Call { callee, .. } = value
                        && types.di.extern_fns.get(callee).is_some_and(|f| {
                            matches!(
                                super::types::extern_return_type(types.di, f),
                                Ok(ValType::NativeHandle(_))
                            )
                        })
                    {
                        continue;
                    }
                    let present = match value {
                        Expr::Ternary {
                            then_expr,
                            else_expr,
                            ..
                        } if matches!(**then_expr, Expr::Null) => else_expr.as_ref(),
                        _ => value,
                    };
                    let vt = infer_expr(types, present, where_at)?;
                    self.check_storage(value, &vt)?;
                    if into_object
                        && matches!(
                            vt,
                            ValType::Object(_)
                                | ValType::ListInstance { .. }
                                | ValType::MapInstance { .. }
                        )
                    {
                        self.move_into_field(field, value, types, where_at)?;
                        continue;
                    }
                    // コレクションのポインタを別の所有者に複製しない。
                    if matches!(
                        value,
                        Expr::Variable { .. } | Expr::Field { .. } | Expr::Ternary { .. }
                    ) && matches!(
                        vt,
                        ValType::ListInstance { .. } | ValType::MapInstance { .. }
                    ) {
                        return Err(err(
                            where_at,
                            format!("フィールド `{field}` に借用中のコレクションを格納できません"),
                        ));
                    }
                }
            }
            Expr::ArrayLit { elements } => {
                elements.iter().try_for_each(check)?;
            }
            Expr::Number(_)
            | Expr::Int(_)
            | Expr::Bool(_)
            | Expr::Null
            | Expr::String(_)
            | Expr::This => {}
        }
        Ok(())
    }

    fn move_into_field(
        &mut self,
        field: &str,
        value: &Expr,
        types: &mut MethodTypes<'_>,
        where_at: &str,
    ) -> Result<(), Diagnostic> {
        match value {
            Expr::Variable { name, .. } => {
                let params: HashSet<String> = types.params.keys().cloned().collect();
                self.move_local(name, &params, "フィールドへの格納", where_at)
            }
            Expr::New { .. } => Ok(()),
            Expr::MethodCall { .. } => match borrowed_chain_root(types, value) {
                Some(root) => Err(err(
                    where_at,
                    format!(
                        "フィールド `{field}` に {root} の借用（メソッドチェーンの結果）は格納できません"
                    ),
                )),
                None => Ok(()),
            },
            _ => Err(err(
                where_at,
                format!(
                    "フィールド `{field}` には所有する値（new・ローカル変数・メソッドの戻り値）を格納してください"
                ),
            )),
        }
    }

    pub fn bind(
        &mut self,
        name: &str,
        ty: &ValType,
        init: Option<&Expr>,
        extents: &super::array::Extents,
        params: &HashSet<String>,
        where_at: &str,
    ) -> Result<(), Diagnostic> {
        if init.is_none() {
            self.without_initializer.insert(name.into());
        }
        if matches!(ty, ValType::Slice(_) | ValType::Array { .. }) && init.is_none() {
            return Err(err(where_at, "Array と Slice の宣言には初期化式が必要です"));
        }
        if matches!(ty, ValType::Slice(_)) {
            self.borrow_slice(init.unwrap(), extents, where_at)?;
            return Ok(());
        }
        if !is_non_copy_type(ty) {
            return Ok(());
        }
        match init {
            Some(Expr::Variable { name, .. }) => self.move_local(name, params, "let", where_at),
            Some(Expr::Index { .. }) => Ok(()),
            Some(expr @ Expr::Field { .. }) if binding(expr, ty) == Action::Copy => Ok(()),
            Some(expr @ Expr::Field { .. }) => {
                if !matches!(ty, ValType::Struct(_) | ValType::Object(_)) {
                    return Err(err(
                        where_at,
                        "借用したコレクションは所有元のフィールドを通じて参照してください",
                    ));
                }
                if super::references::root(expr).is_none()
                    && !matches!(expr,Expr::Field{object,..} if matches!(object.as_ref(),Expr::This))
                {
                    return Err(err(where_at, "一時値のフィールドを借用できません"));
                }
                self.borrowed.insert(name.to_owned());
                if self.pattern_source(expr).is_some() {
                    self.pattern_loans.insert(name.to_owned());
                }
                self.borrow_source(expr);
                Ok(())
            }
            Some(Expr::Call { callee, .. })
                if matches!(callee.as_str(), "#guard:pick" | "#event:29")
                    || callee.starts_with("#rx:sample:")
                    || callee.starts_with("#parallel:") =>
            {
                Ok(())
            }
            Some(Expr::Call { .. }) if matches!(ty, ValType::Struct(_)) => Ok(()),
            Some(Expr::Variant { .. } | Expr::New { .. } | Expr::MethodCall { .. }) => Ok(()),
            None => Err(err(
                where_at,
                format!("非コピー型の変数 `{name}` には初期化式が必要です"),
            )),
            _ => Err(err(
                where_at,
                format!("変数 `{name}` の初期化式の所有権を決定できません"),
            )),
        }
    }

    // A stored view must ultimately refer to a named local or parameter.
    // Copying an existing view keeps the original loan active in the parent block.
    fn borrow_slice(
        &mut self,
        expr: &Expr,
        extents: &super::array::Extents,
        at: &str,
    ) -> Result<(), Diagnostic> {
        match expr {
            Expr::Variable { name, .. } if extents.named_sequence(name) => Ok(()),
            Expr::MethodCall {
                receiver, method, ..
            } if method == "slice" => self.borrow_slice(receiver, extents, at),
            Expr::Field { object, .. } if matches!(object.as_ref(), Expr::Variable { .. }) => {
                Ok(())
            }
            Expr::Ternary {
                then_expr,
                else_expr,
                ..
            } => {
                self.borrow_slice(then_expr, extents, at)?;
                self.borrow_slice(else_expr, extents, at)
            }
            _ => Err(err(
                at,
                "一時値を借用する Slice は保持できません。先に配列を let に束縛してください",
            )),
        }
    }

    fn borrow_source(&mut self, expr: &Expr) {
        match expr {
            Expr::Variable { name, .. } => {
                self.borrowed_owners.insert(name.clone());
            }
            Expr::Field { object, .. } | Expr::Index { object, .. } => self.borrow_source(object),
            Expr::Ternary {
                then_expr,
                else_expr,
                ..
            } => {
                self.borrow_source(then_expr);
                self.borrow_source(else_expr);
            }
            _ => {} // 一時値にはムーブを禁止する名前付き所有元がない。
        }
    }

    pub fn check_return(
        &mut self,
        expr: &Expr,
        ty: &ValType,
        params: &HashSet<String>,
        where_at: &str,
    ) -> Result<(), Diagnostic> {
        if !is_non_copy_type(ty) {
            return Ok(());
        }
        match expr {
            Expr::Variable { name, .. } => self.move_local(name, params, "return", where_at),
            Expr::Call { .. } if matches!(ty, ValType::Struct(_)) => Ok(()),
            Expr::Variant { .. }
            | Expr::New { .. }
            | Expr::StructLit { .. }
            | Expr::MethodCall { .. } => Ok(()),
            Expr::Index { .. } => Ok(()),
            Expr::Field { .. } if binding(expr, ty) == Action::Copy => Ok(()),
            Expr::Field { field, .. } => Err(err(
                where_at,
                format!("借用した非コピーフィールド `.{field}` は return できません"),
            )),
            _ => Err(err(where_at, "この式から非コピー型を return できません")),
        }
    }

    // 呼び出し側で式全体の使用と型を検査してから、直接の let / return だけを消費する。
    fn move_local(
        &mut self,
        name: &str,
        params: &HashSet<String>,
        operation: &str,
        where_at: &str,
    ) -> Result<(), Diagnostic> {
        if params.contains(name) {
            return Err(err(
                where_at,
                format!("引数 `{name}` 由来の非コピー型の所有権を {operation} で移動できません"),
            ));
        }
        if self.region_values.contains(name) {
            return Err(err(
                where_at,
                format!("Arena の値 `{name}` の所有権を {operation} で移動できません"),
            ));
        }
        if self.borrowed.contains(name) {
            return Err(err(
                where_at,
                format!("借用した変数 `{name}` の所有権を {operation} で移動できません"),
            ));
        }
        if self.borrowed_owners.contains(name) || self.loans.iter().any(|l| l.owner == name) {
            return Err(err(
                where_at,
                format!("変数 `{name}` は借用中のため所有権を移動できません"),
            ));
        }
        self.moved.insert(name.to_owned());
        Ok(())
    }
}

fn err(where_at: &str, message: impl Into<String>) -> Diagnostic {
    Diagnostic::new(format!("{}: {}", where_at, message.into()))
}

fn span_diag(span: &Option<crate::ast::SourceSpan>, message: impl Into<String>) -> Diagnostic {
    let mut d = Diagnostic::new(message);
    if let Some(s) = span {
        d = d.at(*s);
    }
    d
}

/// Ownership of a value at a use site, shared by checking and lowering.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Action {
    Copy,
    Move,
    Borrow,
    Drop,
}

pub fn binding(expr: &Expr, ty: &ValType) -> Action {
    if matches!(
        ty,
        ValType::View(_) | ValType::Slice(_) | ValType::Ref(_) | ValType::MutRef(_)
    ) {
        return Action::Borrow;
    }
    if matches!(ty, ValType::Array { .. })
        && matches!(
            expr,
            Expr::New { .. } | Expr::ArrayLit { .. } | Expr::Call { .. } | Expr::MethodCall { .. }
        )
    {
        return Action::Move;
    }
    if !is_non_copy_type(ty) {
        return Action::Copy;
    }
    match expr {
        Expr::Field { object, .. } if matches!(object.as_ref(), Expr::Index { .. }) => Action::Copy,
        Expr::Field { .. } | Expr::This => Action::Borrow,
        Expr::Index { .. } => Action::Copy,
        _ => Action::Move,
    }
}

/// Constructors register before evaluating children, so they can unwind.
/// The ordinary expression path adopts only completed call and index results.
pub fn temporary(expr: &Expr, ty: &ValType) -> Option<Action> {
    let inner = match ty {
        ValType::Nullable(t) => t.as_ref(),
        _ => ty,
    };
    let resource = matches!(
        inner,
        ValType::Decimal
            | ValType::String
            | ValType::Struct(_)
            | ValType::ListInstance { .. }
            | ValType::MapInstance { .. }
    );
    match expr {
        Expr::Call { callee, .. } if callee.starts_with("#parallel:") && resource => {
            Some(Action::Drop)
        }
        Expr::Call { callee, .. }
            if *ty == ValType::Decimal
                && !matches!(callee.as_str(), "#decimal" | "#deref" | "#rawRead") =>
        {
            Some(Action::Drop)
        }
        Expr::Binary { .. } if *ty == ValType::Decimal => Some(Action::Drop),
        Expr::Binary { op, .. } if op == "+" && *ty == ValType::String => Some(Action::Drop),
        Expr::MethodCall { .. } | Expr::Index { .. } if resource => Some(Action::Drop),
        Expr::Ternary { .. }
            if matches!(
                ty,
                ValType::Decimal
                    | ValType::String
                    | ValType::ListInstance { .. }
                    | ValType::MapInstance { .. }
                    | ValType::Object(_)
            ) =>
        {
            Some(Action::Drop)
        }
        Expr::Call { callee, .. }
            if *ty == ValType::String
                && matches!(
                    callee.as_str(),
                    "cCopy"
                        | "cCopyBytes"
                        | "cCopyOwned"
                        | "naxus_string_dup"
                        | "naxus_string_from_owned_cstr"
                        | "naxus_json_quote"
                        | "naxus_http_route_param_string"
                ) =>
        {
            Some(Action::Drop)
        }
        _ => None,
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Resource {
    NativeHandle(String),
    String,
    List(String),
    Map(String),
    Object(String),
    Variant(String),
}

#[derive(Clone, Debug, Default)]
pub struct Plan {
    /// Declaration indices from the root, independent of tags, padding and backend slots.
    pub fields: std::collections::HashMap<String, Vec<(Vec<usize>, Resource)>>,
    pub methods: std::collections::HashMap<(String, String), MethodPlan>,
}

#[derive(Clone, Debug)]
pub struct MethodPlan {
    pub result: ValType,
    pub forward_local: Option<String>,
}

impl Plan {
    pub fn layout(
        &mut self,
        name: &str,
        structs: &std::collections::HashMap<String, crate::ast::StructDecl>,
        classes: &std::collections::HashMap<String, crate::ast::ClassDecl>,
    ) {
        fn walk(
            name: &str,
            structs: &std::collections::HashMap<String, crate::ast::StructDecl>,
            classes: &std::collections::HashMap<String, crate::ast::ClassDecl>,
            path: &mut Vec<usize>,
            out: &mut Vec<(Vec<usize>, Resource)>,
        ) {
            if structs[name].is_enum() {
                if !structs[name].tag_only() {
                    out.push((path.clone(), Resource::Variant(name.into())));
                }
                return;
            }
            for (index, f) in structs[name].fields.iter().enumerate() {
                path.push(index);
                let op = match f.type_name.as_str() {
                    "NativeHandle" => f.type_args.first().cloned().map(Resource::NativeHandle),
                    "string" | "decimal" => Some(Resource::String),
                    "List" => f.type_args.first().cloned().map(Resource::List),
                    "Map" => f.type_args.last().cloned().map(Resource::Map),
                    inner if structs.contains_key(inner) => {
                        walk(inner, structs, classes, path, out);
                        None
                    }
                    obj if classes
                        .get(obj)
                        .is_some_and(|c| c.kind == crate::ast::DeclKind::Object) =>
                    {
                        Some(Resource::Object(obj.to_string()))
                    }
                    _ => None,
                };
                if let Some(r) = op {
                    out.push((path.clone(), r));
                }
                path.pop();
            }
        }
        let mut fields = Vec::new();
        walk(name, structs, classes, &mut Vec::new(), &mut fields);
        self.fields.insert(name.into(), fields);
    }

    pub fn needs_drop(&self, name: &str) -> bool {
        self.fields
            .get(name)
            .is_some_and(|fields| !fields.is_empty())
    }
}
