//! 実行時 object（ヒープ・単一所有・チェーン借用）の静的チェック回帰。

mod support;

use support::{TempNx, assert_check_err, assert_check_ok};

const COUNTER: &str = r#"
object Counter {
  private count: double;
  private label: string;

  add(n: double): Counter {
    this.count = this.count + n;
    return this;
  }

  total() {
    return this.count;
  }
}
"#;

fn app(name: &str, run_body: &str) -> TempNx {
    let fx = TempNx::new(name);
    fx.write("counter.nx", COUNTER);
    fx.write(
        "main.nx",
        &format!(
            r#"
import {{ Counter }} from './counter.nx';
class App {{
  run() {{
{run_body}
  }}
}}
"#
        ),
    );
    fx
}

#[test]
fn chain_move_and_drop_ok() {
    let fx = app(
        "object-ok",
        r#"    let c = new Counter { count: 0.0, label: "a" };
    c.add(1.0).add(2.0);
    let moved = c;
    return moved.total() + new Counter { count: 1.0, label: "t" }.add(1.0).total();"#,
    );
    assert_check_ok(&fx.main_path());
}

#[test]
fn binding_chain_of_named_receiver_rejected() {
    let fx = app(
        "object-chain-bind",
        r#"    let c = new Counter { count: 0.0, label: "a" };
    let d = c.add(1.0);
    return d.total();"#,
    );
    assert_check_err(&fx.main_path(), &["メソッドチェーン", "`c`", "借用"]);
}

#[test]
fn use_after_move_rejected() {
    let fx = app(
        "object-use-after-move",
        r#"    let c = new Counter { count: 0.0, label: "a" };
    let moved = c;
    return c.total();"#,
    );
    assert_check_err(&fx.main_path(), &["`c`", "移動済み"]);
}

#[test]
fn private_field_access_rejected() {
    let fx = app(
        "object-private",
        r#"    let c = new Counter { count: 0.0, label: "a" };
    return c.count;"#,
    );
    assert_check_err(&fx.main_path(), &["private"]);
}

#[test]
fn missing_field_in_new_rejected() {
    let fx = app(
        "object-missing-field",
        r#"    let c = new Counter { count: 0.0 };
    return c.total();"#,
    );
    assert_check_err(&fx.main_path(), &["new Counter", "label"]);
}

#[test]
fn replacing_owned_field_rejected() {
    let fx = app("object-replace-owned", "    return 0.0;");
    fx.write(
        "holder.nx",
        r#"
import { Counter } from './counter.nx';
object Holder {
  private inner: Counter;
  swap(c: Counter) {
    this.inner = c;
    return 0.0;
  }
}
"#,
    );
    fx.write(
        "main.nx",
        r#"
import { Counter } from './counter.nx';
import { Holder } from './holder.nx';
class App {
  run() {
    let h = new Holder { inner: new Counter { count: 0.0, label: "a" } };
    return h.swap(new Counter { count: 1.0, label: "b" });
  }
}
"#,
    );
    assert_check_err(&fx.main_path(), &["this.inner", "置き換えられません"]);
}

#[test]
fn generic_runtime_object_rejected() {
    let fx = app("object-generic", "    return 0.0;");
    fx.write("box.nx", "object Box<T> {\n  private value: T;\n}\n");
    fx.write(
        "main.nx",
        "import { Box } from './box.nx';\nclass App {\n  run() {\n    let unused = new Box<int> { value: 1 };\n    return 0.0;\n  }\n}\n",
    );
    assert_check_err(&fx.main_path(), &["ジェネリック object"]);
}

#[test]
fn object_inside_struct_rejected() {
    let fx = app("object-in-struct", "    return 0.0;");
    fx.write(
        "pair.nx",
        "import { Counter } from './counter.nx';\nstruct Pair {\n  counter: Counter;\n}\n",
    );
    fx.write(
        "main.nx",
        "import { Pair } from './pair.nx';\nclass App {\n  run() {\n    return 0.0;\n  }\n}\n",
    );
    // Struct fields are resolved before classes and objects are loaded.
    let err = naxus_syntax::load_program(&fx.main_path()).unwrap_err();
    assert!(
        err.contains("struct Pair") && err.contains("Counter"),
        "{err}"
    );
}

#[test]
fn mixed_receiver_return_rejected() {
    let fx = app("object-mixed-return", "    return 0.0;");
    fx.write(
        "counter.nx",
        r#"
object Counter {
  private count: double;
  pick(flag: double): Counter {
    if (flag > 0.0) {
      return this;
    }
    return new Counter { count: 0.0 };
  }
}
"#,
    );
    assert_check_err(&fx.main_path(), &["return this", "混在"]);
}

#[test]
fn cyclic_ownership_rejected() {
    let fx = app("object-cycle", "    return 0.0;");
    fx.write("node.nx", "object Node {\n  private next: Node;\n}\n");
    fx.write(
        "main.nx",
        "import { Node } from './node.nx';\nclass App {\n  run() {\n    return 0.0;\n  }\n}\n",
    );
    assert_check_err(&fx.main_path(), &["循環"]);
}
