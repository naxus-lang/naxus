use super::*;

pub fn program_uses_pg(program: &Program, classes: &HashMap<String, ClassDecl>) -> bool {
    for item in &program.items {
        if let TopLevel::Class(c) = item {
            if class_uses_pg(c) {
                return true;
            }
        }
    }
    for class in classes.values() {
        if class_uses_pg(class) {
            return true;
        }
    }
    false
}

pub(crate) fn class_uses_pg(class: &ClassDecl) -> bool {
    for m in &class.methods {
        if m.params
            .iter()
            .any(|p| p.type_name == PG_CONNECTION_BUILTIN)
        {
            return true;
        }
        if block_uses_pg(&m.body) {
            return true;
        }
    }
    false
}

fn block_uses_pg(block: &Block) -> bool {
    for stmt in &block.stmts {
        if stmt_uses_pg(stmt) {
            return true;
        }
    }
    false
}

fn stmt_uses_pg(stmt: &Stmt) -> bool {
    match stmt {
        Stmt::Match { subject, arms } => {
            expr_uses_pg(subject) || arms.iter().any(|arm| block_uses_pg(&arm.body))
        }
        Stmt::Let { init, .. } => init.as_ref().is_some_and(expr_uses_pg),
        Stmt::SetField { value: e, .. } | Stmt::Throw(e) | Stmt::Return(e) | Stmt::Expr(e) => {
            expr_uses_pg(e)
        }
        Stmt::If {
            cond,
            then_branch,
            else_branch,
        } => {
            expr_uses_pg(cond)
                || block_uses_pg(then_branch)
                || else_branch.as_ref().is_some_and(|b| block_uses_pg(b))
        }
        Stmt::For {
            init,
            cond,
            step,
            body,
        } => {
            init.as_ref().is_some_and(|s| stmt_uses_pg(s.as_ref()))
                || cond.as_ref().is_some_and(expr_uses_pg)
                || step.as_ref().is_some_and(expr_uses_pg)
                || block_uses_pg(body)
        }
        Stmt::WithScope { body: b, .. } | Stmt::Block(b) => block_uses_pg(b),
    }
}

fn expr_uses_pg(expr: &Expr) -> bool {
    match expr {
        Expr::Arrow { .. } => false,
        Expr::Variant { args, .. } => args.iter().flatten().any(expr_uses_pg),
        Expr::MethodCall {
            receiver,
            method,
            args,
            ..
        } => {
            if let Expr::Variable { name, .. } = receiver.as_ref() {
                if name == PG_CONNECTION_BUILTIN {
                    return method.as_str() == "open";
                }
            }
            expr_uses_pg(receiver) || args.iter().any(expr_uses_pg)
        }
        Expr::Call { args, .. } => args.iter().any(expr_uses_pg),
        Expr::Binary { left, right, .. } => expr_uses_pg(left) || expr_uses_pg(right),
        Expr::Ternary {
            cond,
            then_expr,
            else_expr,
        } => expr_uses_pg(cond) || expr_uses_pg(then_expr) || expr_uses_pg(else_expr),
        Expr::Field { object, .. } => expr_uses_pg(object),
        Expr::Index { object, index } => expr_uses_pg(object) || expr_uses_pg(index),
        Expr::IndexAssign {
            object,
            index,
            value,
        } => expr_uses_pg(object) || expr_uses_pg(index) || expr_uses_pg(value),
        Expr::Assign { value, .. } => expr_uses_pg(value),
        Expr::New {
            entries,
            struct_fields,
            ..
        } => {
            entries
                .iter()
                .any(|(a, b)| expr_uses_pg(a) || expr_uses_pg(b))
                || struct_fields.iter().any(|(_, e)| expr_uses_pg(e))
        }
        Expr::AnonStructLit { fields } => fields.iter().any(|(_, e)| expr_uses_pg(e)),
        Expr::StructLit { fields, .. } => fields.iter().any(|(_, e)| expr_uses_pg(e)),
        Expr::ArrayLit { elements } => elements.iter().any(expr_uses_pg),
        Expr::Variable { .. }
        | Expr::This
        | Expr::Number(_)
        | Expr::Int(_)
        | Expr::Bool(_)
        | Expr::Null
        | Expr::String(_) => false,
    }
}

pub fn program_uses_list(program: &Program) -> bool {
    for item in &program.items {
        match item {
            TopLevel::Struct(st) | TopLevel::Enum(st) => {
                for f in &st.fields {
                    if f.type_name == LIST_BUILTIN {
                        return true;
                    }
                }
            }
            TopLevel::Class(class) => {
                for m in &class.methods {
                    if m.params.iter().any(|p| p.type_name.starts_with("List<"))
                        || m.return_type_name
                            .as_deref()
                            .is_some_and(|t| t.starts_with("List<"))
                        || block_uses_list(&m.body)
                    {
                        return true;
                    }
                }
            }
            TopLevel::Function(_) => {}
        }
    }
    false
}

fn block_uses_list(block: &Block) -> bool {
    for stmt in &block.stmts {
        match stmt {
            Stmt::Match { subject, arms } => {
                if expr_uses_list(subject) || arms.iter().any(|arm| block_uses_list(&arm.body)) {
                    return true;
                }
            }
            Stmt::Let { init, .. } => {
                if init.as_ref().is_some_and(expr_uses_list) {
                    return true;
                }
            }
            Stmt::SetField { value: e, .. } | Stmt::Throw(e) | Stmt::Return(e) | Stmt::Expr(e) => {
                if expr_uses_list(e) {
                    return true;
                }
            }
            Stmt::If {
                cond,
                then_branch,
                else_branch,
            } => {
                if expr_uses_list(cond)
                    || block_uses_list(then_branch)
                    || else_branch.as_ref().is_some_and(|b| block_uses_list(b))
                {
                    return true;
                }
            }
            Stmt::For {
                init,
                cond,
                step,
                body,
            } => {
                if init.as_ref().is_some_and(|s| stmt_uses_map_init(s))
                    || cond.as_ref().is_some_and(expr_uses_list)
                    || step.as_ref().is_some_and(expr_uses_list)
                    || block_uses_list(body)
                {
                    return true;
                }
            }
            Stmt::WithScope { body: b, .. } | Stmt::Block(b) => {
                if block_uses_list(b) {
                    return true;
                }
            }
        }
    }
    false
}

fn expr_uses_list(expr: &Expr) -> bool {
    match expr {
        Expr::Variant { args, .. } => args.iter().flatten().any(expr_uses_list),
        Expr::MethodCall {
            receiver, method, ..
        } => {
            method == "length"
                || method == "add"
                || method == "reserve"
                || method == "remove"
                || method == "pop"
                || method == "at"
                || expr_uses_list(receiver)
        }
        Expr::Call { args, .. } => args.iter().any(expr_uses_list),
        Expr::Binary { left, right, .. } => expr_uses_list(left) || expr_uses_list(right),
        Expr::Ternary {
            cond,
            then_expr,
            else_expr,
        } => expr_uses_list(cond) || expr_uses_list(then_expr) || expr_uses_list(else_expr),
        Expr::Field { object, .. } => expr_uses_list(object),
        Expr::Index { object, index } => expr_uses_list(object) || expr_uses_list(index),
        Expr::IndexAssign {
            object,
            index,
            value,
        } => expr_uses_list(object) || expr_uses_list(index) || expr_uses_list(value),
        Expr::Assign { value, .. } => expr_uses_list(value),
        Expr::StructLit { fields, .. } => fields.iter().any(|(_, e)| expr_uses_list(e)),
        Expr::New {
            entries,
            struct_fields,
            type_name,
            ..
        } => {
            type_name == LIST_BUILTIN
                || entries
                    .iter()
                    .any(|(a, b)| expr_uses_list(a) || expr_uses_list(b))
                || struct_fields.iter().any(|(_, e)| expr_uses_list(e))
        }
        _ => false,
    }
}

pub fn program_uses_builtin_map(
    program: &Program,
    classes: &std::collections::HashMap<String, ClassDecl>,
) -> bool {
    for item in &program.items {
        if let TopLevel::Struct(st) = item {
            for f in &st.fields {
                if f.type_name == MAP_BUILTIN {
                    return true;
                }
            }
        }
        let TopLevel::Class(class) = item else {
            continue;
        };
        for p in &class.ctor_params {
            if p.type_name == MAP_BUILTIN {
                return true;
            }
        }
        for method in &class.methods {
            if block_uses_map(&method.body) {
                return true;
            }
        }
    }
    let _ = classes;
    false
}

fn block_uses_map(block: &Block) -> bool {
    for stmt in &block.stmts {
        match stmt {
            Stmt::Match { subject, arms } => {
                if expr_uses_map(subject) || arms.iter().any(|arm| block_uses_map(&arm.body)) {
                    return true;
                }
            }
            Stmt::Let { init, .. } => {
                if init.as_ref().is_some_and(expr_uses_map) {
                    return true;
                }
            }
            Stmt::SetField { value: e, .. } | Stmt::Throw(e) | Stmt::Return(e) | Stmt::Expr(e) => {
                if expr_uses_map(e) {
                    return true;
                }
            }
            Stmt::If {
                cond,
                then_branch,
                else_branch,
            } => {
                if expr_uses_map(cond)
                    || block_uses_map(then_branch)
                    || else_branch.as_ref().is_some_and(|b| block_uses_map(b))
                {
                    return true;
                }
            }
            Stmt::For {
                init,
                cond,
                step,
                body,
            } => {
                if init.as_ref().is_some_and(|s| stmt_uses_map_init(s))
                    || cond.as_ref().is_some_and(expr_uses_map)
                    || step.as_ref().is_some_and(expr_uses_map)
                    || block_uses_map(body)
                {
                    return true;
                }
            }
            Stmt::WithScope { body: b, .. } | Stmt::Block(b) => {
                if block_uses_map(b) {
                    return true;
                }
            }
        }
    }
    false
}

fn stmt_uses_map_init(stmt: &Stmt) -> bool {
    match stmt {
        Stmt::Let { init, .. } => init.as_ref().is_some_and(expr_uses_map),
        _ => false,
    }
}

fn expr_uses_map(expr: &Expr) -> bool {
    match expr {
        Expr::Arrow { .. } => false,
        Expr::Variant { args, .. } => args.iter().flatten().any(expr_uses_map),
        Expr::New { type_name, .. } => type_name == MAP_BUILTIN,
        Expr::AnonStructLit { .. } => false,
        Expr::Call { args, .. } => args.iter().any(expr_uses_map),
        Expr::MethodCall {
            receiver,
            method,
            args,
            ..
        } => {
            if let Expr::Variable { name, .. } = receiver.as_ref() {
                if name == "Http" && method == "parseQuery" {
                    return true;
                }
            }
            expr_uses_map(receiver) || args.iter().any(expr_uses_map)
        }
        Expr::Binary { left, right, .. } => expr_uses_map(left) || expr_uses_map(right),
        Expr::Ternary {
            cond,
            then_expr,
            else_expr,
        } => expr_uses_map(cond) || expr_uses_map(then_expr) || expr_uses_map(else_expr),
        Expr::Field { object, .. } => expr_uses_map(object),
        Expr::Index { object, index } => expr_uses_map(object) || expr_uses_map(index),
        Expr::IndexAssign {
            object,
            index,
            value,
        } => expr_uses_map(object) || expr_uses_map(index) || expr_uses_map(value),
        Expr::Assign { value, .. } => expr_uses_map(value),
        Expr::StructLit { fields, .. } => fields.iter().any(|(_, e)| expr_uses_map(e)),
        Expr::ArrayLit { elements } => elements.iter().any(expr_uses_map),
        Expr::Variable { .. }
        | Expr::This
        | Expr::Number(_)
        | Expr::Int(_)
        | Expr::Bool(_)
        | Expr::Null
        | Expr::String(_) => false,
    }
}

pub(super) fn program_uses_string_eq(
    program: &crate::ast::Program,
    classes: &HashMap<String, ClassDecl>,
) -> bool {
    for item in &program.items {
        if let crate::ast::TopLevel::Class(c) = item {
            if class_uses_string_eq(c) {
                return true;
            }
        }
    }
    for class in classes.values() {
        if class.name != ENTRY_CLASS && class_uses_string_eq(class) {
            return true;
        }
    }
    false
}

fn class_uses_string_eq(class: &ClassDecl) -> bool {
    for m in &class.methods {
        if block_uses_string_eq(&m.body) {
            return true;
        }
    }
    false
}

fn block_uses_string_eq(block: &crate::ast::Block) -> bool {
    for stmt in &block.stmts {
        if stmt_uses_string_eq(stmt) {
            return true;
        }
    }
    false
}

fn stmt_uses_string_eq(stmt: &crate::ast::Stmt) -> bool {
    match stmt {
        Stmt::Match { subject, arms } => {
            expr_uses_string_eq(subject) || arms.iter().any(|arm| block_uses_string_eq(&arm.body))
        }
        crate::ast::Stmt::Let { init, .. } => init.as_ref().is_some_and(expr_uses_string_eq),
        Stmt::SetField { value: e, .. } | Stmt::Throw(e) | Stmt::Return(e) | Stmt::Expr(e) => {
            expr_uses_string_eq(e)
        }
        crate::ast::Stmt::If {
            cond,
            then_branch,
            else_branch,
        } => {
            expr_uses_string_eq(cond)
                || block_uses_string_eq(then_branch)
                || else_branch
                    .as_ref()
                    .is_some_and(|b| block_uses_string_eq(b))
        }
        crate::ast::Stmt::For {
            init,
            cond,
            step,
            body,
        } => {
            init.as_ref()
                .is_some_and(|s| stmt_uses_string_eq(s.as_ref()))
                || cond.as_ref().is_some_and(expr_uses_string_eq)
                || step.as_ref().is_some_and(expr_uses_string_eq)
                || block_uses_string_eq(body)
        }
        Stmt::WithScope { body: b, .. } | Stmt::Block(b) => block_uses_string_eq(b),
    }
}

fn expr_uses_string_eq(expr: &crate::ast::Expr) -> bool {
    match expr {
        Expr::Arrow { .. } => false,
        Expr::Variant { args, .. } => args.iter().flatten().any(expr_uses_string_eq),
        crate::ast::Expr::Call { callee, args } => {
            callee == "naxus_string_eq" || args.iter().any(expr_uses_string_eq)
        }
        crate::ast::Expr::MethodCall { receiver, args, .. } => {
            expr_uses_string_eq(receiver) || args.iter().any(expr_uses_string_eq)
        }
        crate::ast::Expr::Binary { left, right, .. } => {
            expr_uses_string_eq(left) || expr_uses_string_eq(right)
        }
        crate::ast::Expr::Ternary {
            cond,
            then_expr,
            else_expr,
        } => {
            expr_uses_string_eq(cond)
                || expr_uses_string_eq(then_expr)
                || expr_uses_string_eq(else_expr)
        }
        crate::ast::Expr::Field { object, .. } => expr_uses_string_eq(object),
        crate::ast::Expr::Index { object, index } => {
            expr_uses_string_eq(object) || expr_uses_string_eq(index)
        }
        crate::ast::Expr::IndexAssign {
            object,
            index,
            value,
        } => {
            expr_uses_string_eq(object) || expr_uses_string_eq(index) || expr_uses_string_eq(value)
        }
        crate::ast::Expr::Assign { value, .. } => expr_uses_string_eq(value),
        crate::ast::Expr::StructLit { fields, .. } => {
            fields.iter().any(|(_, e)| expr_uses_string_eq(e))
        }
        crate::ast::Expr::New {
            entries,
            struct_fields,
            ..
        } => {
            entries
                .iter()
                .any(|(a, b)| expr_uses_string_eq(a) || expr_uses_string_eq(b))
                || struct_fields.iter().any(|(_, e)| expr_uses_string_eq(e))
        }
        crate::ast::Expr::AnonStructLit { fields } => {
            fields.iter().any(|(_, e)| expr_uses_string_eq(e))
        }
        crate::ast::Expr::ArrayLit { elements } => elements.iter().any(expr_uses_string_eq),
        crate::ast::Expr::Variable { .. }
        | crate::ast::Expr::This
        | crate::ast::Expr::Number(_)
        | crate::ast::Expr::Int(_)
        | crate::ast::Expr::Bool(_)
        | crate::ast::Expr::Null
        | crate::ast::Expr::String(_) => false,
    }
}
