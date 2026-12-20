mod support;

use std::path::PathBuf;

use support::{assert_check_err, assert_check_ok};

#[test]
fn factory_infers_a_generic_object_and_reads_it_in_the_same_expression() {
    let root =
        PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../examples/generic-factory/main.nx");
    assert_check_ok(&root);
}

#[test]
fn generic_object_cannot_be_stored() {
    let root =
        PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../examples/generic-factory/main.nx");
    let fx = support::TempNx::new("generic-factory-store");
    let main = fx.write(
        "main.nx",
        r#"
import { Maker } from './maker.nx';
class App {
  constructor(private maker: Maker) {}
  run() {
    let box = this.maker.make(3.0);
    return 0.0;
  }
}
"#,
    );
    // The example's maker lives next to its main. Copy the two dependencies.
    let dir = root.parent().unwrap();
    std::fs::copy(dir.join("maker.nx"), fx.dir.join("maker.nx")).unwrap();
    std::fs::copy(dir.join("box.nx"), fx.dir.join("box.nx")).unwrap();
    assert_check_err(&main, &["同じ式"]);
}
