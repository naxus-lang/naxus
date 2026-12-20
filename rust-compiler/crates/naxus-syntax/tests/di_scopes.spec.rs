mod support;

use std::path::Path;

use naxus_syntax::{check, load_program, resolve};
use support::{TempNx, assert_check_ok, assert_err_contains};

const EXAMPLE: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/../../../examples/di-scopes");

#[test]
fn example_checks_both_legal_edges_without_allocating_request_objects_at_startup() {
    let program = load_program(&Path::new(EXAMPLE).join("main.nx")).unwrap();
    let mut di = resolve(&program).unwrap();
    check(&mut di).unwrap();
    assert!(di.warnings.is_empty());
    assert_eq!(di.providers, ["AppScope", "AppConfig", "App"]);
    assert_eq!(
        di.scope_providers["HttpRequestScope"],
        ["RequestCache", "CacheReader", "RequestHandler"]
    );
    for name in ["RequestHandler", "RequestCache"] {
        assert_eq!(
            di.decorator_artifacts.class_scopes[name],
            "HttpRequestScope"
        );
    }
}

#[test]
fn shared_service_cannot_retain_request_cache() {
    let program = load_program(&Path::new(EXAMPLE).join("invalid/main.nx")).unwrap();
    let err = resolve(&program).unwrap_err();
    assert_err_contains(
        &err,
        &[
            "AuditService (アプリ共有) → RequestCache (HttpRequestScope)",
            "cache",
        ],
    );
}

// Unlike the example, these projects have no HTTP-named types.
fn project() -> TempNx {
    let tmp = TempNx::new("di-scopes");
    tmp.write(
        "packages/@naxus/di/scoped.nx",
        include_str!("../../../../packages/@naxus/di/scoped.nx"),
    );
    tmp.write("world-scope.nx", "class WorldScope {}");
    tmp.write("scene-scope.nx", "class SceneScope {}");
    tmp.write("config.nx", "class Config {}");
    tmp.write(
        "cache.nx",
        "import { Scoped } from '@naxus/di/scoped';
        import { WorldScope } from './world-scope.nx';
        @Scoped(WorldScope) class Cache {}",
    );
    tmp.write(
        "main.nx",
        "import { Service } from './service.nx';
        class App { run() { return 0.0; } }",
    );
    tmp
}

fn service(tmp: &TempNx, decl: &str) {
    tmp.write(
        "service.nx",
        &format!(
            "import {{ Cache }} from './cache.nx';
        import {{ Config }} from './config.nx';
        import {{ SceneScope }} from './scene-scope.nx';
        import {{ WorldScope }} from './world-scope.nx';
        import {{ Scoped }} from '@naxus/di/scoped';
        {decl}"
        ),
    );
}

fn assert_resolve_err(tmp: &TempNx, needles: &[&str]) {
    let program = load_program(&tmp.main_path()).unwrap();
    assert_err_contains(&resolve(&program).unwrap_err(), needles);
}

#[test]
fn child_can_retain_shared_config() {
    let tmp = project();
    service(
        &tmp,
        "@Scoped(WorldScope) class Service { constructor(config: Config) {} }",
    );
    assert_check_ok(&tmp.main_path());
}

#[test]
fn child_can_retain_same_scope_cache() {
    let tmp = project();
    service(
        &tmp,
        "@Scoped(WorldScope) class Service { constructor(cache: Cache) {} }",
    );
    assert_check_ok(&tmp.main_path());
}

#[test]
fn imported_service_cannot_retain_sibling_even_outside_app_ctor_graph() {
    let tmp = project();
    service(
        &tmp,
        "@Scoped(SceneScope) class Service { constructor(cache: Cache) {} }",
    );
    assert_resolve_err(&tmp, &["Service (SceneScope) → Cache (WorldScope)"]);
}

#[test]
fn scoped_requires_one_resolved_class_identifier() {
    let tmp = project();
    tmp.write("shape.nx", "struct Shape { x: int; }");
    tmp.write(
        "main.nx",
        "import { Service } from './service.nx';
        import { Shape } from './shape.nx'; class App { run() { return 0.0; } }",
    );
    for (args, reason) in [
        ("MissingScope", "MissingScope"),
        ("Shape", "class `Shape` を解決できません"),
        ("\"WorldScope\"", "class 名"),
        ("", "引数は 1 個"),
        ("WorldScope, SceneScope", "引数は 1 個"),
    ] {
        service(&tmp, &format!("@Scoped({args}) class Service {{}}"));
        assert_resolve_err(&tmp, &["Scoped", reason]);
    }
}

#[test]
fn scoped_is_only_for_classes_and_cannot_be_repeated() {
    let tmp = project();
    for (decl, reason) in [
        (
            "class Service { @Scoped(WorldScope) run() { return 0.0; } }",
            "Service.run",
        ),
        (
            "@Scoped(WorldScope) struct Service { n: int; }",
            "struct Service",
        ),
        (
            "@Scoped(WorldScope) @Scoped(SceneScope) class Service {}",
            "1 個だけ",
        ),
    ] {
        service(&tmp, decl);
        assert_resolve_err(&tmp, &["@Scoped", reason]);
    }
}

#[test]
fn app_cannot_declare_itself_request_scoped_to_bypass_the_lifetime_check() {
    let tmp = project();
    tmp.write(
        "main.nx",
        "import { Cache } from './cache.nx';
        @Scoped(WorldScope) class App { constructor(cache: Cache) {} run() { return 0.0; } }",
    );
    assert_resolve_err(&tmp, &["App", "アプリ共有", "@Scoped(WorldScope)"]);
}

fn boundary_project(body: &str) -> TempNx {
    let tmp = project();
    tmp.write(
        "packages/@naxus/di/app-scope.nx",
        include_str!("../../../../packages/@naxus/di/app-scope.nx"),
    );
    tmp.write(
        "service.nx",
        "import { WorldScope } from './world-scope.nx';
        import { Scoped } from '@naxus/di/scoped'; import { Config } from './config.nx';
        @Scoped(WorldScope) class Service { constructor(config: Config) {}
          read(): double { return 1.0; }
        }",
    );
    tmp.write(
        "main.nx",
        &format!(
            "import {{ Service }} from './service.nx';
        import {{ SceneScope }} from './scene-scope.nx';
        import {{ AppScope }} from '@naxus/di/app-scope';
        class App {{ constructor(private factory: AppScope) {{}} run() {{ {body} return 0.0; }} }}"
        ),
    );
    tmp
}

#[test]
fn child_only_prerequisite_is_owned_by_app_not_by_child() {
    let tmp = boundary_project(
        "this.factory.withScope<WorldScope>(w => { w.resolve<Service>().read(); });",
    );
    let mut di = resolve(&load_program(&tmp.main_path()).unwrap()).unwrap();
    check(&mut di).unwrap();
    assert!(di.providers.iter().any(|name| name == "Config"));
    assert_eq!(di.scope_providers["WorldScope"], ["Service"]);
}

#[test]
fn child_method_can_open_a_sibling_from_the_same_parent() {
    let tmp = boundary_project(
        "this.factory.withScope<WorldScope>(w => { w.resolve<Service>().run(); });",
    );
    tmp.write(
        "scene.nx",
        "import { SceneScope } from './scene-scope.nx';
        import { Scoped } from '@naxus/di/scoped'; @Scoped(SceneScope) class Scene {
          read(): double { return 1.0; }
        }",
    );
    tmp.write(
        "service.nx",
        "import { AppScope } from '@naxus/di/app-scope';
        import { WorldScope } from './world-scope.nx'; import { Scoped } from '@naxus/di/scoped';
        import { Scene } from './scene.nx'; @Scoped(WorldScope) class Service {
          constructor(private parent: AppScope) {}
          run(): void { this.parent.withScope<SceneScope>(s => { s.resolve<Scene>().read(); }); }
        }",
    );
    let mut di = resolve(&load_program(&tmp.main_path()).unwrap()).unwrap();
    check(&mut di).unwrap();
    assert_eq!(di.scope_providers["WorldScope"], ["Service"]);
    assert_eq!(di.scope_providers["SceneScope"], ["Scene"]);
    assert_eq!(di.providers, ["AppScope", "App"]);
}

#[test]
fn ordinary_method_names_do_not_become_reserved() {
    let tmp = project();
    service(
        &tmp,
        "class Service {
        withScope(n: double): double { return n; }
        resolve(): double { return 1.0; }
    }",
    );
    tmp.write("main.nx", "import { Service } from './service.nx';
        class App { constructor(private service: Service) {}
          run() { this.service.withScope<WorldScope>(1.0); return this.service.resolve<WorldScope>(); }
        }");
    assert_check_ok(&tmp.main_path());
}

#[test]
fn invalid_boundary_usage_fails_before_codegen() {
    for (body, note) in [
        (
            "this.factory.withScope<SceneScope>(s => { s.resolve<Service>().read(); });",
            "wrong scope",
        ),
        ("this.factory.withScope<Unknown>(s => {});", "unknown kind"),
        (
            "this.factory.withScope<WorldScope>(s => { s.resolve<Unknown>().read(); });",
            "unknown root",
        ),
        (
            "this.factory.withScope<WorldScope>(s => {}); s.resolve<Service>().read();",
            "escaped handle",
        ),
        (
            "this.factory.withScope<WorldScope>(s => { let x = s; });",
            "handle used as a value",
        ),
        (
            "this.factory.withScope<WorldScope>(s => { let x = s.resolve<Service>(); });",
            "raw scoped value",
        ),
        (
            "this.factory.withScope<WorldScope>(s => { let x = 1.0; }); console.log(x);",
            "escaped callback local",
        ),
        (
            "this.factory.withScope<WorldScope>(s => { if (true) { return 1.0; } });",
            "callback return",
        ),
        (
            "this.missing.withScope<WorldScope>(s => {});",
            "unbound factory",
        ),
    ] {
        let tmp = boundary_project(body);
        let p = load_program(&tmp.main_path()).expect("valid syntax");
        let result = resolve(&p).and_then(|mut di| check(&mut di).map_err(|e| e.to_string()));
        assert!(result.is_err(), "{note}: {body}");
    }
}
