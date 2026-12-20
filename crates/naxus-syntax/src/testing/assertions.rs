use super::*;

pub(super) fn assertion(
    stmt: &mut Stmt,
    at: &str,
    span: SourceSpan,
    imports: &BTreeSet<String>,
    spec: bool,
    server: bool,
) -> Result<()> {
    let Stmt::Expr(Expr::MethodCall {
        receiver,
        method,
        args,
        ..
    }) = stmt
    else {
        return Ok(());
    };
    if !named(receiver, "Expect") {
        return Ok(());
    }
    if !imports.contains("Expect") {
        return Err(format!("{at}: Expect を import してください"));
    }
    for arg in &mut *args {
        if let Expr::MethodCall {
            receiver,
            method,
            args,
            ..
        } = arg
            && named(receiver, "TestApp")
        {
            if !spec || !imports.contains("TestApp") {
                return Err(format!("{at}: TestApp は spec 専用です"));
            }
            let symbol = match (server, method.as_str(), args.as_slice()) {
                (false, "stdout", []) => "nx_test_stdout",
                (false, "exitCode", []) => "nx_test_exit",
                (true, "port", []) => "nx_test_port",
                (true, "get", [_]) => "nx_test_get",
                (true, "status", []) => "nx_test_http_status",
                _ => {
                    return Err(format!(
                        "{at}: TestApp.{} の引数または @Server の指定を確認してください",
                        method
                    ));
                }
            };
            *arg = call(symbol, std::mem::take(args));
        }
    }
    let cond = match (method.as_str(), args.as_slice()) {
        ("equal", [a, b]) => comparison(a.clone(), "==", b.clone()),
        ("notEqual", [a, b]) => comparison(a.clone(), "!=", b.clone()),
        ("greaterThan", [a, b]) => comparison(a.clone(), ">", b.clone()),
        ("lessThan", [a, b]) => comparison(a.clone(), "<", b.clone()),
        ("isTrue", [a]) => a.clone(),
        ("isFalse", [a]) => comparison(a.clone(), "==", Expr::Bool(false)),
        ("isNull", [a]) => comparison(a.clone(), "==", Expr::Null),
        ("isNotNull", [a]) => comparison(a.clone(), "!=", Expr::Null),
        _ => return Err(format!("{at}: Expect.{method} の名前または引数が不正です")),
    };
    let msg = format!("{at}: Expect.{method} failed");
    *stmt = Stmt::If {
        cond,
        then_branch: block(vec![], span),
        else_branch: Some(block(vec![fail(msg)], span)),
    };
    Ok(())
}

pub(super) fn transform(
    b: &mut Block,
    f: &mut impl FnMut(&mut Stmt, SourceSpan) -> Result<()>,
) -> Result<()> {
    for (i, stmt) in b.stmts.iter_mut().enumerate() {
        match stmt {
            Stmt::If {
                then_branch,
                else_branch,
                ..
            } => {
                transform(then_branch, f)?;
                if let Some(other) = else_branch {
                    transform(other, f)?;
                }
            }
            Stmt::For { body, .. } | Stmt::WithScope { body, .. } | Stmt::Block(body) => {
                transform(body, f)?
            }
            Stmt::Match { arms, .. } => {
                for a in arms {
                    transform(&mut a.body, f)?;
                }
            }
            _ => (),
        }
        f(stmt, b.spans.get(i).copied().unwrap_or_default())?;
    }
    Ok(())
}
