#[allow(dead_code)]
mod support;
use naxus_syntax::{check, di::ResolvedDi, load_program, resolve};
use std::path::Path;
use support::{TempNx, assert_err_contains};

fn analyze(tmp: &TempNx) -> Result<ResolvedDi, String> {
    let mut di = resolve(&load_program(&tmp.main_path())?)?;
    check(&mut di).map_err(|d| d.to_string())?;
    Ok(di)
}

fn fixture() -> TempNx {
    let t = TempNx::new("class-rules");
    // Use the actual library, resolving its imports from its own directory.
    let root = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../..")
        .canonicalize()
        .unwrap();
    let mut imports = String::new();
    for name in [
        "query",
        "query-service",
        "query-handler",
        "query-store",
        "command",
        "command-handler",
        "shared",
        "commands",
        "queries",
        "strict-layers",
    ] {
        let class = naxus_syntax::naming::kebab_stem_to_class(name);
        imports.push_str(&format!(
            "import {{ {class} }} from '{}/packages/@naxus/cqrs/{name}.nx';\n",
            root.display()
        ));
    }
    for (name, path) in [
        ("Controller", "http/controller"),
        ("Get", "http/get"),
        ("HttpRequest", "http/http-request"),
        ("HttpResponse", "http/http-response"),
        ("Interceptor", "di/interceptor"),
        ("Scoped", "di/scoped"),
        ("UseInterceptor", "di/use-interceptor"),
    ] {
        imports.push_str(&format!(
            "import {{ {name} }} from '{}/packages/@naxus/{path}.nx';\n",
            root.display()
        ));
    }
    t.write("rules.nx", &format!("{imports}class Rules {{}}"));
    t.write("main.nx","import { Rules } from './rules.nx'; import { Lookup } from './lookup.nx'; class App { constructor(private q: Lookup) {} run(){return 0.0;} }");
    t.write("lookup.nx","import { Store } from './store.nx'; @QueryHandler() class Lookup {constructor(private s: Store){}}");
    t.write("store.nx", "@QueryStore() class Store {}");
    t
}

#[test]
fn level_two_is_optional_and_level_three_requires_intermediate_layers() {
    let t = fixture();
    analyze(&t).unwrap();
    let root = std::fs::read_to_string(t.main_path()).unwrap();
    t.write(
        "main.nx",
        &root.replace("class App", "@StrictLayers() class App"),
    );
    assert_err_contains(&analyze(&t).unwrap_err(), &["Lookup", "QueryService"]);
    t.write(
        "lookup.nx",
        "import { Store } from './store.nx'; class Lookup {constructor(private s: Store){}}",
    );
    t.write("store.nx", "class Store {}");
    analyze(&t).unwrap();
}

#[test]
fn checks_unreachable_classes_role_conflicts_and_both_directions() {
    let t = fixture();
    t.write("main.nx","import { Rules } from './rules.nx'; import { Lookup } from './lookup.nx'; class App {run(){return 0.0;}}");
    for role in ["@Command()", ""] {
        t.write("store.nx", &format!("{role} class Store {{}}"));
        assert_err_contains(
            &analyze(&t).unwrap_err(),
            &["lookup.nx:1:", "Lookup → Store"],
        );
    }
    t.write("store.nx", "@Shared() @Query() class Store {}");
    assert_err_contains(
        &analyze(&t).unwrap_err(),
        &["役割の競合", "Shared", "Query"],
    );
    t.write("store.nx", "@Query() class Store {}");
    t.write("lookup.nx","import { Store } from './store.nx'; @CommandHandler() class Lookup {constructor(private s: Store){}}");
    assert_err_contains(&analyze(&t).unwrap_err(), &["Lookup → Store", "Command"]);
}

#[test]
fn no_indirect_escape_through_shared_or_ordinary_service() {
    let t = fixture();
    t.write("writer.nx", "@Command() class Writer {}");
    for role in ["Shared", "QueryService"] {
        t.write("store.nx",&format!("import {{ Writer }} from './writer.nx'; @{role}() class Store {{ constructor(private w: Writer) {{}} }}"));
        assert_err_contains(
            &analyze(&t).unwrap_err(),
            &["store.nx:1:", "App → Lookup → Store → Writer"],
        );
    }
}

#[test]
fn only_direct_files_sorted_and_no_duplicate_injection() {
    let t = fixture();
    t.write("main.nx","import { Rules } from './rules.nx'; import { Bus } from './bus.nx'; class App { constructor(private bus: Bus){} run(){return 0.0;} }");
    t.write("bus.nx","import * from './features'; @Queries() class Bus { constructor(private existing: Alpha){} }");
    t.write(
        "features/nested/ignored.nx",
        "invalid file in a subdirectory",
    );
    t.write("features/zulu.nx","import { Payload } from '../payload.nx'; @QueryHandler() class Zulu {handle(r: Payload): void {}}");
    t.write("features/alpha.nx","import { Other } from '../other.nx'; import { Hidden } from '../hidden.nx'; @QueryHandler() class Alpha { handle(r: Other): int { return r.id; } }");
    t.write(
        "features/not-selected.nx",
        "@CommandHandler() class NotSelected {}",
    );
    t.write("hidden.nx", "@QueryHandler() class Hidden {}");
    t.write("payload.nx", "struct Payload {id: int;}");
    t.write("other.nx", "struct Other {id: int;}");
    let p = load_program(&t.main_path()).unwrap();
    assert_eq!(p.direct_imports["Bus"], ["Alpha", "NotSelected", "Zulu"]);
    let di = analyze(&t).unwrap();
    let bus = &di.classes["Bus"];
    assert_eq!(bus.ctor_params.len(), 2);
    assert_eq!(bus.ctor_params[0].name, "existing");
    assert_eq!(bus.methods.len(), 2);
    assert!(
        !di.providers
            .iter()
            .any(|p| p == "Hidden" || p == "NotSelected")
    );
    t.write("features/zulu.nx", "@QueryHandler() class Zulu {}");
    assert_err_contains(&analyze(&t).unwrap_err(), &["Zulu", "handle"]);
    t.write(
        "features/zulu.nx",
        "@QueryHandler() class Zulu {handle(r: int): void {}}",
    );
    assert_err_contains(&analyze(&t).unwrap_err(), &["Zulu", "struct"]);
}

#[test]
fn generic_decorator_composition_and_dependency_filter() {
    let t = TempNx::new("third-party");
    t.write(
        "guard.nx",
        "@decorator() class Guard {compose(t: ClassRef){t.allowDependencies(Guard);}}",
    );
    t.write(
        "role.nx",
        "import { Guard } from './guard.nx'; @decorator() @Guard() class Role {}",
    );
    t.write("task.nx","import { Role } from './role.nx'; import { Payload } from './payload.nx'; @Role() class Task { runTask(p: Payload): int {return p.id;} }");
    t.write("payload.nx", "struct Payload {id: int;}");
    t.write("custom.nx","@decorator() class Custom { compose(t: ClassRef){let tasks=t.getDependencies().withDecorator(Guard); t.forwardOne(\"dispatch\",tasks.getMethods(\"runTask\"));} }");
    t.write("main.nx","import { Custom } from './custom.nx'; import { Task } from './task.nx'; @Custom() class App {constructor(private task: Task){} run(){let p = new Payload {id:1}; console.log(this.dispatch(p)); return 0.0;} }");
    let di = analyze(&t).unwrap();
    assert!(
        di.classes["App"]
            .methods
            .iter()
            .any(|m| m.name == "dispatch")
    );
    t.write(
        "guard.nx",
        "@decorator() @Guard() class Guard { compose(t: ClassRef){t.allowDependencies(Guard);} }",
    );
    assert_err_contains(&analyze(&t).unwrap_err(), &["循環", "Guard"]);
}

#[test]
fn scope_resolution_and_generated_injection_are_checked() {
    let t = fixture();
    t.write("app-scope.nx", "class AppScope {}");
    t.write("scope.nx", "class Scope {}");
    t.write(
        "guard.nx",
        "@decorator() class Guard {compose(t: ClassRef){t.allowDependencies(AppScope);}}",
    );
    t.write(
        "lookup.nx",
        r#"import { AppScope } from './app-scope.nx';
import { Scope } from './scope.nx';
import { Guard } from './guard.nx';
import { Store } from './store.nx';
@Guard() class Lookup {
 constructor(private scopes: AppScope){}
 test(): void {this.scopes.withScope<Scope>(s => {s.resolve<Store>().work();});}
}"#,
    );
    assert_err_contains(&analyze(&t).unwrap_err(), &["Lookup → Store", "AppScope"]);
    t.write("lookup.nx","import { Store } from './store.nx'; import { Auto } from './auto.nx'; @Auto() @Query() class Lookup {}");
    t.write("auto.nx","@decorator() class Auto {compose(t: ClassRef){t.inject(t.getImports().withDecorator(Command));}}");
    t.write("store.nx", "@Command() class Store {}");
    assert_err_contains(&analyze(&t).unwrap_err(), &["Lookup → Store", "Query"]);
}

#[test]
fn unknown_directory_and_manual_method_conflict_are_diagnostics() {
    let t = fixture();
    t.write(
        "lookup.nx",
        "import * from './missing'; @Queries() class Lookup {}",
    );
    assert_err_contains(&analyze(&t).unwrap_err(), &["missing"]);
    t.write("lookup.nx","import * from './features'; @Queries() class Lookup {execute(r: Payload): int {return 1;}}");
    t.write("features/single.nx","import { Payload } from '../payload.nx'; @QueryHandler() class Single {handle(r: Payload): int {return 1;}}");
    t.write("payload.nx", "struct Payload {id: int;}");
    assert_err_contains(&analyze(&t).unwrap_err(), &["execute(Payload)", "重複"]);
}

#[test]
fn injected_dependencies_obey_lifetime_rules() {
    let t = fixture();
    t.write("lookup.nx","import { Store } from './store.nx'; import { Auto } from './auto.nx'; @Auto() class Lookup {}");
    t.write("auto.nx","@decorator() class Auto {compose(t: ClassRef){t.inject(t.getImports().withDecorator(Query));}}");
    t.write("scope.nx", "class Scope {}");
    t.write(
        "store.nx",
        "import { Scope } from './scope.nx'; @Scoped(Scope) @Query() class Store {}",
    );
    assert_err_contains(
        &analyze(&t).unwrap_err(),
        &["DI スコープ違反", "Lookup", "Store", "Scope"],
    );
}

#[test]
fn strict_controller_exempts_only_applied_hooks() {
    let t = fixture();
    t.write("main.nx","import { Rules } from './rules.nx'; import { Lookup } from './lookup.nx'; @StrictLayers() class App {constructor(private controller: Lookup){} run(){Http.serve(9090.0, this.controller); return 0.0;}}");
    t.write(
        "audit.nx",
        "@Interceptor() class Audit { before(): void {} after(): void {} error(): void {} }",
    );
    let source = r#"import { Audit } from './audit.nx';
@Controller("/api")
@UseInterceptor(Audit)
class Lookup {
  constructor(private audit: Audit) {}
  @Get("/list")
  list() { return new HttpResponse { status: 200.0, body: "ok", contentType: "" }; }
}"#;
    t.write("lookup.nx", source);
    analyze(&t).unwrap();
    t.write("lookup.nx", &source.replace("@UseInterceptor(Audit)", ""));
    assert_err_contains(
        &analyze(&t).unwrap_err(),
        &["Lookup → Audit", "QueryHandler"],
    );
}

#[test]
fn command_adapter_cannot_relabel_a_query_as_a_driver() {
    let t = fixture();
    t.write("lookup.nx","import { Store } from './store.nx'; @CommandStore(Store) class Lookup {constructor(private db: Store){}}");
    assert_err_contains(&analyze(&t).unwrap_err(), &["Lookup → Store", "Query"]);
}

#[test]
fn missing_handler_fails_at_execute() {
    let t = fixture();
    t.write("lookup.nx", "@Queries() class Lookup {}");
    t.write("request.nx", "struct Request { id: int; }");
    t.write("main.nx","import { Rules } from './rules.nx'; import { Lookup } from './lookup.nx'; import { Request } from './request.nx'; class App {constructor(private bus: Lookup){} run(){let r = new Request { id: 1 }; this.bus.execute(r); return 0.0;}}");
    assert_err_contains(&analyze(&t).unwrap_err(), &["main.nx:", "execute"]);
}
