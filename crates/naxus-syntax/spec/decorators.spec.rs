//! デコレータ基盤の統合テスト。

mod support;

use naxus_syntax::diagnostic::DiagnosticSeverity;
use naxus_syntax::{check, load_program, registered_handler_names, resolve};
use support::{TempNx, assert_err_contains};

#[test]
fn resolve_warns_on_unregistered_decorator_handler() {
    let tmp = TempNx::new("decorator-warn");
    tmp.write(
        "marker.nx",
        r#"@decorator()
class Marker {
  constructor(label: string) {
  }
}"#,
    );
    tmp.write(
        "svc.nx",
        r#"class Svc {
  ping() {
    return 0.0;
  }
}"#,
    );
    tmp.write(
        "main.nx",
        r#"import { Marker } from './marker.nx';
import { Svc } from './svc.nx';

class App {
  constructor(private svc: Svc) {}

  @Marker("ping")
  run() {
    return 0.0;
  }
}"#,
    );

    assert!(
        !registered_handler_names().contains("Marker"),
        "test assumes Marker has no handler"
    );

    let program = load_program(&tmp.main_path()).expect("load");
    let mut di = resolve(&program).expect("resolve");
    assert!(
        di.warnings.iter().any(|w| {
            w.severity == DiagnosticSeverity::Warning
                && w.message.contains("Marker")
                && w.message.contains("未登録")
        }),
        "expected unregistered handler warning, got: {:?}",
        di.warnings
    );
    check(&mut di).expect("check should pass");
}

#[test]
fn meta_decorator_requires_empty_parens() {
    let tmp = TempNx::new("meta-paren");
    tmp.write(
        "bad.nx",
        r#"@decorator
class Bad {
  constructor() {
  }
}"#,
    );
    tmp.write(
        "main.nx",
        r#"import { Bad } from './bad.nx';

class App {
  run() {
    return 0.0;
  }
}"#,
    );
    let program = load_program(&tmp.main_path()).expect("load");
    let err = resolve(&program).expect_err("meta without parens");
    assert_err_contains(&err, &["@decorator()", "()` 必須"]);
}

#[test]
fn route_metadata_does_not_depend_on_the_decorator_name() {
    let tmp = TempNx::new("route-meta");
    tmp.write(
        "http-request.nx",
        r#"struct HttpRequest {
  method: string;
  path: string;
  query: string;
  body: string;
  headers: Map<string, string>;
}"#,
    );
    tmp.write(
        "http-response.nx",
        r#"struct HttpResponse {
  status: double;
  body: string;
  contentType: string;
}"#,
    );
    tmp.write(
        "fetch.nx",
        r#"@decorator()
class Fetch {
  constructor(path: string) {}
  describe() {
    return new RouteRole { method: "GET", path: "path", prefix: "", compose: "" };
  }
}"#,
    );
    tmp.write(
        "send.nx",
        r#"@decorator()
class Send {
  constructor(path: string) {}
  describe() {
    return new RouteRole { method: "POST", path: "path", prefix: "", compose: "" };
  }
}"#,
    );
    tmp.write(
        "get.nx",
        r#"@decorator()
class Get {
  constructor(path: string) {}
}"#,
    );
    tmp.write(
        "main.nx",
        r#"import { HttpRequest } from './http-request.nx';
import { HttpResponse } from './http-response.nx';
import { Fetch } from './fetch.nx';
import { Send } from './send.nx';
import { Get } from './get.nx';

class App {
  @Fetch("/ping")
  ping() {
    return new HttpResponse { status: 200.0, body: "ok", contentType: "text/plain" };
  }

  @Fetch("/users/:id")
  user(id: int) {
    return new HttpResponse { status: 200.0, body: "one", contentType: "text/plain" };
  }

  @Send("/users")
  create(req: HttpRequest) {
    return new HttpResponse { status: 200.0, body: req.body, contentType: "text/plain" };
  }

  @Get("/ignored")
  ignored() {
    return new HttpResponse { status: 200.0, body: "no", contentType: "text/plain" };
  }

  run() {
    return 0.0;
  }
}"#,
    );
    let program = load_program(&tmp.main_path()).expect("load");
    let di = resolve(&program).expect("resolve");
    let routes = di
        .decorator_artifacts
        .http_routes
        .get("App")
        .expect("routes");
    assert_eq!(routes.len(), 3, "{routes:?}");
    assert_eq!(routes[0].http_method, "GET");
    assert_eq!(routes[0].path, "/ping");
    assert_eq!(routes[1].path, "/users/:id");
    assert!(routes[1].path_param.is_some());
    assert_eq!(routes[2].http_method, "POST");
    assert_eq!(routes[2].path, "/users");
    assert!(
        di.warnings.iter().any(|w| w.message.contains("Get")),
        "a Get without describe must stay inert: {:?}",
        di.warnings
    );
    assert!(
        di.warnings.iter().all(|w| !w.message.contains("Fetch")),
        "{:?}",
        di.warnings
    );
}

#[test]
fn compose_keeps_constructor_order_and_rejects_a_handwritten_handle() {
    let tmp = TempNx::new("route-compose");
    tmp.write(
        "http-request.nx",
        r#"struct HttpRequest {
  method: string;
  path: string;
  query: string;
  body: string;
  headers: Map<string, string>;
}"#,
    );
    tmp.write(
        "http-response.nx",
        r#"struct HttpResponse {
  status: double;
  body: string;
  contentType: string;
}"#,
    );
    tmp.write(
        "fetch.nx",
        r#"@decorator()
class Fetch {
  constructor(path: string) {}
  describe() {
    return new RouteRole { method: "GET", path: "path", prefix: "", compose: "" };
  }
}"#,
    );
    tmp.write(
        "area.nx",
        r#"@decorator()
class Area {
  constructor(prefix: string) {}
  describe() {
    return new RouteRole { method: "", path: "", prefix: "prefix", compose: "" };
  }
}"#,
    );
    tmp.write(
        "bundle.nx",
        r#"@decorator()
class Bundle {
  constructor() {}
  describe() {
    return new RouteRole { method: "", path: "", prefix: "", compose: "ctor" };
  }
}"#,
    );
    tmp.write(
        "left.nx",
        r#"import { HttpResponse } from './http-response.nx';
import { Fetch } from './fetch.nx';
import { Area } from './area.nx';

@Area("/left")
class Left {
  @Fetch("/a")
  a() {
    return new HttpResponse { status: 200.0, body: "a", contentType: "text/plain" };
  }
}"#,
    );
    tmp.write(
        "right.nx",
        r#"import { HttpResponse } from './http-response.nx';
import { Fetch } from './fetch.nx';
import { Area } from './area.nx';

@Area("/right")
class Right {
  @Fetch("/b")
  b() {
    return new HttpResponse { status: 200.0, body: "b", contentType: "text/plain" };
  }
}"#,
    );
    tmp.write(
        "main.nx",
        r#"import { HttpRequest } from './http-request.nx';
import { Right } from './right.nx';
import { Left } from './left.nx';
import { Bundle } from './bundle.nx';

@Bundle()
class App {
  constructor(private right: Right, private left: Left) {}
  run() {
    return 0.0;
  }
}"#,
    );
    let program = load_program(&tmp.main_path()).expect("load");
    let di = resolve(&program).expect("resolve");
    let routes = di
        .decorator_artifacts
        .http_routes
        .get("App")
        .expect("composed");
    assert_eq!(
        routes.iter().map(|r| r.path.as_str()).collect::<Vec<_>>(),
        vec!["/right/b", "/left/a"]
    );

    tmp.write(
        "main.nx",
        r#"import { HttpRequest } from './http-request.nx';
import { HttpResponse } from './http-response.nx';
import { Bundle } from './bundle.nx';
import { Left } from './left.nx';

@Bundle()
class App {
  constructor(private left: Left) {}
  handle(req: HttpRequest) {
    return new HttpResponse { status: 200.0, body: "own", contentType: "text/plain" };
  }
  run() {
    return 0.0;
  }
}"#,
    );
    tmp.write(
        "left.nx",
        r#"import { HttpResponse } from './http-response.nx';
import { Fetch } from './fetch.nx';
class Left {
  @Fetch("/a")
  a() {
    return new HttpResponse { status: 200.0, body: "a", contentType: "text/plain" };
  }
}"#,
    );
    let program = load_program(&tmp.main_path()).expect("load");
    let err = resolve(&program).expect_err("handwritten handle");
    assert!(err.contains("手書き") && err.contains("handle"), "{err}");
}
