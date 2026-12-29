use super::{Supported, hex, ty};
use naxus_syntax::ast::{Block, Expr, Stmt};

pub(super) fn expr(x: &Expr) -> Supported {
    match x {
        Expr::Variable { name, .. } => println!("id {name}"),
        Expr::This => println!("this"),
        Expr::Int(n) => println!("int {n}"),
        Expr::Number(n) => println!("number {:016x}", n.to_bits()),
        Expr::Bool(b) => println!("bool {b}"),
        Expr::Null => println!("null"),
        Expr::String(s) => println!("str {}", hex(s)),
        Expr::AnonStructLit { fields } => {
            for (name, value) in fields {
                expr(value)?;
                println!("init {name}");
            }
            println!("anonymous {}", fields.len());
        }
        Expr::ArrayLit { elements } => {
            for item in elements {
                expr(item)?;
            }
            println!("array {}", elements.len());
        }
        Expr::Binary { op, left, right } => {
            expr(left)?;
            expr(right)?;
            println!("bin {op}");
        }
        Expr::Field { object, field } => {
            expr(object)?;
            println!("field {field}");
        }
        Expr::Call { callee, args } => {
            for arg in args {
                expr(arg)?;
            }
            if callee == "#setField" {
                println!("assign");
            } else {
                println!("call {callee} {}", args.len());
            }
        }
        // The Rust parser represents a free layout query as a method on
        // #layout. Project its name, type arguments and values independently.
        Expr::MethodCall {
            receiver,
            method,
            type_args,
            args,
            ..
        } if matches!(receiver.as_ref(), Expr::Variable { name, .. } if name == "#layout") => {
            for arg in args {
                expr(arg)?;
            }
            println!("generic {} {}", ty(method, type_args), args.len());
        }
        Expr::MethodCall {
            receiver,
            method,
            type_args,
            args,
            ..
        } => {
            if !type_args.is_empty() {
                return Err("explicit method type arguments");
            }
            expr(receiver)?;
            for arg in args {
                expr(arg)?;
            }
            println!("invoke {method} {}", args.len());
        }
        Expr::New {
            region: None,
            type_name,
            type_args,
            entries,
            struct_fields,
            field_map: None,
            ..
        } if entries.is_empty() => {
            for (key, value) in struct_fields {
                expr(value)?;
                println!("init {key}");
            }
            println!("new {} {}", ty(type_name, type_args), struct_fields.len());
        }
        Expr::Arrow {
            params,
            is_async: false,
            body,
        } => {
            println!("lambda {}", params.len());
            for param in params {
                if param.is_variadic || !param.type_name.is_empty() {
                    return Err("typed or variadic lambda");
                }
                println!("binding {}", param.name);
            }
            block(body)?;
        }
        Expr::Assign { name, value } => {
            println!("id {name}");
            expr(value)?;
            println!("assign");
        }
        Expr::Index { object, index } | Expr::IndexAssign { object, index, .. } => {
            expr(object)?;
            expr(index)?;
            println!("index");
            if let Expr::IndexAssign { value, .. } = x {
                expr(value)?;
                println!("assign");
            }
        }
        _ => return Err("expression"),
    }
    Ok(())
}

pub(super) fn block(b: &Block) -> Supported {
    println!("block");
    for item in &b.stmts {
        statement(item)?;
    }
    println!("endblock");
    Ok(())
}

fn statement(s: &Stmt) -> Supported {
    match s {
        Stmt::Let {
            name,
            type_ann,
            init,
        } => {
            if let Some(v) = init {
                expr(v)?;
            }
            let t = type_ann.as_ref().map(|t| ty(&t.name, &t.type_args));
            println!(
                "let {name} {} {}",
                t.as_deref().unwrap_or("-"),
                init.is_some() as u8
            );
        }
        Stmt::If {
            cond,
            then_branch,
            else_branch,
        } => {
            expr(cond)?;
            println!("if");
            block(then_branch)?;
            if let Some(b) = else_branch {
                println!("else");
                block(b)?;
            }
            println!("endif");
        }
        Stmt::Block(b) => block(b)?,
        Stmt::For {
            init,
            cond,
            step,
            body,
        } => {
            println!("for");
            if let Some(init) = init {
                statement(init)?;
            }
            println!("cond");
            if let Some(cond) = cond {
                expr(cond)?;
            }
            println!("step");
            if let Some(step) = step {
                expr(step)?;
            }
            block(body)?;
        }
        Stmt::Match { subject, arms } => {
            expr(subject)?;
            println!("match");
            for a in arms {
                println!("arm {} {}", a.variant, a.binding.as_deref().unwrap_or("-"));
                block(&a.body)?;
            }
            println!("endmatch");
        }
        Stmt::Return(v) => {
            expr(v)?;
            println!("return");
        }
        Stmt::Throw(v) => {
            expr(v)?;
            println!("throw");
        }
        Stmt::Expr(v) => {
            expr(v)?;
            println!("stmt");
        }
        Stmt::SetField { field, value } => {
            println!("this\nfield {field}");
            expr(value)?;
            println!("assign\nstmt");
        }
        Stmt::WithScope { .. } => return Err("withScope"),
    }
    Ok(())
}
