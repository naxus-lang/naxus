use crate::{DiStorage, emit_module};
use naxus_syntax::ast::{FileDecl, TopLevel};
use naxus_syntax::{Program, load_program, parse_source_file};
use std::{fs, process::Command};

fn fixture() -> Program {
    let mut p = load_program(&crate::workspace().join("examples/pg/main.nx")).unwrap();
    let FileDecl::Struct(response) = parse_source_file(include_str!(
        "../../../../packages/@naxus/http/http-response.nx"
    ))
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
fn balanced_allocations_on_move_loop_and_direct_read() {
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
        static int result, state, clears, fault, copies;
        extern void *naxus_c_copy(const char *, long long);
        void *test_copy(const char *s, long long len) {
            // Fail while constructing the first row, after both column names were read.
            if (fault == 1 && ++copies == 4) return NULL;
            return naxus_c_copy(s, len);
        }
        void *PQconnectdb(const char *s) { assert(!connected); connected = 1; return &connected; }
        void PQfinish(void *p) { assert(connected && p == &connected); connected = 0; }
        unsigned PQstatus(void *p) { return fault == 3; }
        const char *PQparameterStatus(void *p,const char *s) { return "UTF8"; }
        unsigned PQtransactionStatus(void *p) { return state; }
        void *PQexecParams(void *p,const char *s,int n,void *a,void *b,void *c,void *d,int fmt) {
            assert(!result && connected && p==&connected);
            state = !strcmp(s,"BEGIN") ? 2 : 0;
            result = 1;
            return &result;
        }
        void *PQexec(void *p,const char *s) {
            assert(!result && connected && p==&connected);
            if (!calls) baseline = live;
            if (calls % 4 == 0 && calls < 12) assert(live == baseline);
            ++calls;
            if (fault == 2) return NULL;
            result = 2;
            return &result;
        }
        void PQclear(void *r) { assert(r==&result && result); result=0; ++clears; }
        unsigned PQresultStatus(void *r) { assert(result); return result; }
        int PQntuples(void *r) { return 1; }
        int PQnfields(void *r) { return 2; }
        const char *PQfname(void *r,int i) { return i?"id":"name"; }
        unsigned PQftype(void *r,int i) { return i?23:25; }
        int PQgetisnull(void *r,int row,int i) { return 0; }
        int PQgetlength(void *r,int row,int i) { return calls>12||i?1:2; }
        const char *PQgetvalue(void *r,int row,int i) { assert(result); return calls>12?"0":i?(fault==4?"x":"1"):"ok"; }
        extern double __naxus_user_main(void);
        int main(void) {
            assert(__naxus_user_main() == 0);
            assert(!connected && calls == 13 && clears == 15 && !result && live == 0);
            for (fault = 1; fault <= 4; ++fault) {
                clears = calls = copies = 0;
                assert(__naxus_user_main() != 0);
                assert(!connected && !result && !state && live == 0);
                assert(clears == (fault == 2 ? 2 : fault == 3 ? 0 : 3));
            }
        }
    "#).unwrap();
    for mode in [DiStorage::Arena, DiStorage::Stack] {
        let ir = emit_module(&fixture(), mode)
            .unwrap()
            .replace("@naxus_c_copy(", "@test_copy(")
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
            cc.current_dir(crate::workspace())
                .args([
                    "-fsanitize=address,undefined",
                    "-fno-sanitize-recover=all",
                    "-Wno-override-module",
                    "-include"
                ])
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
