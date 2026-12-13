//! タプル式 `(a, b)` のパース。

use naxus_syntax::ast::{Expr, FileDecl};
use naxus_syntax::parse_source_file;

#[test]
fn parse_tuple_lit_two_elems() {
    let src = r#"
class App {
  run() {
    let t = (1.0, 2.0);
    return t;
  }
}
"#;
    let file = parse_source_file(src).expect("parse");
    let FileDecl::Class(c) = file.decl else {
        panic!("class");
    };
    let m = &c.methods[0];
    let init = match &m.body.stmts[0] {
        naxus_syntax::ast::Stmt::Let { init: Some(e), .. } => e,
        _ => panic!("let"),
    };
    match init {
        Expr::TupleLit { elements } => assert_eq!(elements.len(), 2),
        other => panic!("expected TupleLit, got {other:?}"),
    }
}
