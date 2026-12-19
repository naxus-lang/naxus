mod support;
use support::{TempNx, assert_check_ok, assert_load_err};

#[test]
fn grouped_import_selects_only_named_files() {
    let fx = TempNx::new("official");
    fx.write("packages/@naxus/http/controller.nx", "class Controller {}");
    fx.write(
        "packages/@naxus/http/http-options.nx",
        "class HttpOptions {}",
    );
    fx.write("packages/@naxus/http/unused.nx", "invalid");
    let main = fx.write(
        "main.nx",
        "import { Controller, HttpOptions } from '@naxus/http';
        class App { constructor(private c: Controller, private o: HttpOptions) {}
        run() { return 0.0; } }",
    );
    assert_check_ok(&main);
    std::fs::remove_file(fx.dir.join("packages/@naxus/http/http-options.nx")).unwrap();
    assert_load_err(&main, &["@naxus/http/http-options"]);
}

#[test]
fn obsolete_imports_are_rejected_even_if_present() {
    let fx = TempNx::new("obsolete");
    for (old, new) in [
        ("stdlib/http/get", "@naxus/http/get"),
        (
            "packages/naxus-http/http-options",
            "@naxus/http/http-options",
        ),
        ("packages/naxus-db-orm/schema", "@naxus/orm/schema"),
    ] {
        fx.write(&format!("{old}.nx"), "class Fake {}");
        let main = fx.write(
            "main.nx",
            &format!("import {{ Fake }} from '{old}'; class App {{}}"),
        );
        assert_load_err(&main, &[old, new, "廃止"]);
    }
}

#[test]
fn official_import_cannot_traverse_to_a_sibling() {
    let fx = TempNx::new("traversal");
    let main = fx.write(
        "main.nx",
        "import { Fake } from '@naxus/../fake'; class App {}",
    );
    assert_load_err(&main, &["不正", "@naxus/../fake"]);
}
