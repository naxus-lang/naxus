mod support;

use support::{TempNx, assert_check_err, assert_check_ok, assert_load_err};

const FFI: &str = r#"
import { Owns } from './owns.nx';
@Owns("destroy")
extern type Store;
extern function acquire(): NativeHandle<Store>;
extern function size(h: NativeHandle<Store>): int;
extern function destroy(h: NativeHandle<Store>): void;
"#;
const OWNER: &str = "import { Store, size } from './store-ffi.nx';
object Holder {
  private handle: NativeHandle<Store>;
  count(): int { return size(this.handle); }
}";
const APP: &str = "import { acquire } from './store-ffi.nx';
import { Holder } from './holder.nx';
class App {
  run() {
    let a = new Holder { handle: acquire() };
    let b = a;
    console.log(b.count());
    return 0.0;
  }
}";

fn project() -> TempNx {
    let fx = TempNx::new("typed-resource");
    fx.write(
        "owns.nx",
        r#"@decorator() class Owns {
        constructor(private release:string) {}
        describe() { return new Role {resource:"native"}; }
    }"#,
    );
    fx.write("store-ffi.nx", FFI);
    fx.write("holder.nx", OWNER);
    fx.write("main.nx", APP);
    fx
}

#[test]
fn release_role_is_defined_in_source_and_resolved_locally() {
    let fx = project();
    assert_check_ok(&fx.main_path());
    fx.write("holder.nx", &OWNER.replace("Store, size", "size"));
    assert_load_err(&fx.main_path(), &["Store", "import"]);
    fx.write("holder.nx", OWNER);
    fx.write(
        "store-ffi.nx",
        &FFI.replace("destroy(h: NativeHandle<Store>", "destroy(h: native"),
    );
    assert_load_err(&fx.main_path(), &["解放関数", "NativeHandle<Store>"]);
}

#[test]
fn extern_type_must_come_from_the_imported_module() {
    let fx = project();
    fx.write("empty-ffi.nx", "extern function other(): int;");
    fx.write("holder.nx", &OWNER.replace("store-ffi", "empty-ffi"));
    assert_load_err(&fx.main_path(), &["Store", "empty-ffi"]);
}

#[test]
fn naked_handle_cannot_escape_or_be_aliased() {
    let fx = project();
    for stmt in [
        "let h = this.handle;",
        "return this.handle;",
        "destroy(this.handle);",
        "let b = new Holder {handle:this.handle};",
        "size(acquire());",
    ] {
        fx.write(
            "holder.nx",
            &OWNER
                .replace("return size", &format!("{stmt} return size"))
                .replace("Store, size", "Store, size, destroy, acquire"),
        );
        assert_check_err(
            &fx.main_path(),
            &[if stmt.starts_with("destroy") {
                "直接呼び出せません"
            } else {
                "NativeHandle"
            }],
        );
    }
}
