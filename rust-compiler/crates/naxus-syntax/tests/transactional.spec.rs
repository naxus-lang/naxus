mod support;

use std::path::PathBuf;

use naxus_syntax::{check, load_program, resolve};
use support::{TempNx, assert_check_ok};

#[test]
fn check_pg_example_with_transactional() {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../examples/pg/main.nx");
    assert_check_ok(&root);
}

#[test]
fn transaction_metadata_does_not_depend_on_the_decorator_name() {
    let tmp = TempNx::new("txn-meta");
    tmp.write(
        "unit-of-work.nx",
        r#"@decorator()
class UnitOfWork {
  describe() {
    return new TxRole { owner: "Store", handle: "handle", begin: "open", end: "close" };
  }
}"#,
    );
    tmp.write(
        "store.nx",
        r#"class Store {
  private handle: native;
  constructor() {}
  open(): double { return 0.0; }
  close(handle: native, commit: double): double { return commit; }
}"#,
    );
    tmp.write(
        "transactional.nx",
        r#"@decorator()
class Transactional {
  constructor() {}
}"#,
    );
    tmp.write(
        "main.nx",
        r#"import { UnitOfWork } from './unit-of-work.nx';
import { Store } from './store.nx';
import { Transactional } from './transactional.nx';

class App {
  constructor(private store: Store) {}

  @UnitOfWork()
  run() { return 0.0; }

  @Transactional()
  other() { return 0.0; }
}"#,
    );
    let program = load_program(&tmp.main_path()).expect("load");
    let mut di = resolve(&program).expect("resolve");
    let spec = di
        .decorator_artifacts
        .transaction
        .clone()
        .expect("metadata");
    assert_eq!(spec.owner, "Store");
    assert_eq!(spec.begin, "open");
    assert_eq!(spec.end, "close");
    assert!(
        di.decorator_artifacts
            .transactional_methods
            .contains(&("App".into(), "run".into()))
    );
    assert!(
        !di.decorator_artifacts
            .transactional_methods
            .contains(&("App".into(), "other".into()))
    );
    check(&mut di).expect("check");
}
