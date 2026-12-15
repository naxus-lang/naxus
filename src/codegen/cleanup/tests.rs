use crate::codegen::{DiStorage, emit_module};
use naxus_syntax::ast::{FileDecl, TopLevel};
use naxus_syntax::{Program, load_program, parse_source_file};
use std::{fs, path::Path, process::Command};

fn fixture() -> Program {
    let mut p = load_program(Path::new("examples/pg/main.nx")).unwrap();
    let FileDecl::Struct(response) =
        parse_source_file(include_str!("../../../stdlib/http/http-response.nx"))
            .unwrap()
            .decl
    else {
        unreachable!()
    };
    p.items.push(TopLevel::Struct(response));
    let FileDecl::Class(service) = parse_source_file(
        r#"class PgService {
          constructor(private pg: Pg) {}
          response(body: string): HttpResponse {
            return new HttpResponse { status: 200.0, body: body, contentType: "text/plain" };
          }
          label(flag: double) {
            let original = new UserRow { id: 1, name: "kept" };
            if (flag > 0.0) {
              let moved = original;
              return moved.name;
            }
            return original.name;
          }
          probe() {
            let users = Tables.users;
            for (let i = 0; i < 3; i = i + 1) {
              let rows = this.pg.from(users).select(users.name, users.id).many();
              let moved = rows;
              console.log(moved[0].name);
              this.pg.from(users).select(users.name, users.id).many();
              this.pg.from(users).select(users.name, users.id).many();
              let row = this.pg.from(users).select(users.name, users.id).many()[0];
              let m = new Map<string, string> {};
              m.set("key", row.name);
              let saved = m["key"];
              let movedMap = m;
              movedMap["key"] = "changed";
              console.log(saved);
              let s = this.label(1.0);
              s = this.label(0.0);
              movedMap.set(s, true ? (s = "changed") : s);
              let first = this.response(movedMap["kept"]);
              this.response("next");
              console.log(first.body);
            }
            return this.pg.scalar("SELECT 1");
          }
        }"#,
    )
    .unwrap()
    .decl
    else {
        unreachable!()
    };
    let slot = p
        .items
        .iter_mut()
        .find(|t| matches!(t, TopLevel::Class(c) if c.name == service.name))
        .unwrap();
    let mut service = service;
    naxus_syntax::load::bind_constants(&mut service, &p.imported_module_bindings).unwrap();
    *slot = TopLevel::Class(service);
    p
}

#[test]
fn early_return_preserves_returned_string_before_drop() {
    let ir = emit_module(&fixture(), DiStorage::Arena).unwrap();
    let label = ir
        .split("define ptr @PgService_label(")
        .nth(1)
        .unwrap()
        .split("\n}")
        .next()
        .unwrap();
    for path in label.split("  ret ptr ").take(2) {
        assert!(path.contains("@naxus_string_dup("));
        assert!(
            path.rfind("@naxus_string_dup(").unwrap()
                < path.rfind("@naxus_drop_fields_UserRow(").unwrap()
        );
    }
}

// Count runtime and generated allocations even on hosts without LeakSanitizer.
// The mock checks that the connection is still usable after every query.
#[test]
#[ignore = "requires clang with AddressSanitizer"]
fn balanced_allocations_on_move_loop_and_partial_decode() {
    let dir = std::env::temp_dir().join(format!("naxus-drops-{}", std::process::id()));
    fs::create_dir_all(&dir).unwrap();
    let header = dir.join("track.h");
    let driver = dir.join("driver.c");
    let ll = dir.join("fixture.ll");
    let bin = dir.join("fixture");
    fs::write(
        &header,
        r#"
        #include <stdlib.h>
        #include <assert.h>
        #include <string.h>
        extern int live;
        static inline void *count(void *p) { if (p) ++live; return p; }
        static inline void *resize(void *p, size_t n) {
            return p ? realloc(p, n) : count(malloc(n));
        }
        void *tracked_malloc(size_t n);
        void tracked_free(void *p);
        #define aligned_alloc(a,n) count(aligned_alloc(a,n))
        #define malloc(n) tracked_malloc(n)
        #define calloc(n, s) count(calloc(n, s))
        #define realloc(p, n) resize(p, n)
        #define free(p) tracked_free(p)
    "#,
    )
    .unwrap();
    fs::write(&driver, r#"
        #undef malloc
        #undef free
        int live, calls, connected, baseline;
        void *tracked_malloc(size_t n) { return count(malloc(n)); }
        void tracked_free(void *p) { if (p) --live; free(p); }
        void *naxus_pg_connect(void *s) { assert(!connected); connected = 1; return &connected; }
        double naxus_pg_close(void *p) { assert(connected && p == &connected); connected = 0; return 0; }
        double naxus_pg_ds_begin_request_txn(void *p) { assert(connected && p == &connected); return 0; }
        double naxus_pg_ds_end_request_txn(void *p, double commit) { assert(connected && p == &connected && commit == 1); return 0; }
        double naxus_pg_scalar(void *p, void *s) { assert(connected && p == &connected); return 0; }
        char *naxus_pg_bound_rows(void *p, void *s, void *v) { abort(); }
        double naxus_pg_execute(void *p, void *s) { abort(); }
        char *naxus_pg_ds_query_json(void *p, void *s) {
            assert(connected && p == &connected);
            if (!calls) baseline = live;
            if (calls % 4 == 0) assert(live == baseline);
            switch (calls++ % 4) {
                case 0:
                case 3: return count(strdup("[{\"name\":\"ok\",\"id\":1}]"));
                case 1: return count(strdup("[{\"name\":\"a\",\"id\":1},{\"name\":\"b\",\"id\":false}]"));
                default: return NULL;
            }
        }
        extern double __naxus_user_main(void);
        int main(void) {
            assert(__naxus_user_main() == 0);
            assert(!connected && calls == 12 && live == 0);
        }
    "#).unwrap();
    for mode in [DiStorage::Arena, DiStorage::Stack] {
        let ir = emit_module(&fixture(), mode)
            .unwrap()
            .replace("@main()", "@unused_entry()")
            .replace("@malloc(", "@tracked_malloc(")
            .replace("@free(", "@tracked_free(");
        fs::write(&ll, ir).unwrap();
        let mut cc = if cfg!(target_os = "macos") {
            let mut cmd = Command::new("xcrun");
            cmd.arg("clang");
            cmd
        } else {
            Command::new("clang")
        };
        assert!(
            cc.args(["-fsanitize=address", "-Wno-override-module", "-include"])
                .arg(&header)
                .arg(&ll)
                .arg(&driver)
                .args([
                    "runtime/naxus_rt.c",
                    "runtime/naxus_map.c",
                    "runtime/naxus_list.c",
                    "runtime/naxus_json.c"
                ])
                .arg("-o")
                .arg(&bin)
                .status()
                .unwrap()
                .success()
        );
        let output = Command::new(&bin).output().unwrap();
        assert!(
            output.status.success(),
            "{mode:?}: {}",
            String::from_utf8_lossy(&output.stderr)
        );
        assert_eq!(output.stdout, b"ok\nok\nchanged\n".repeat(3));
    }
    fs::remove_dir_all(dir).unwrap();
}
