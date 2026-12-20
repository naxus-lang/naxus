use crate::{DiStorage, emit_module};
use naxus_syntax::load_program;
use std::{fs, process::Command};

#[test]
fn json_list_decode_frees_rows_on_success_and_mid_array_failure() {
    let dir = std::env::temp_dir().join(format!("naxus-json-list-{}", std::process::id()));
    fs::create_dir_all(&dir).unwrap();
    for name in ["main.nx", "item.nx"] {
        fs::copy(
            crate::workspace().join(format!("examples/json-list/{name}")),
            dir.join(name),
        )
        .unwrap();
    }
    let header = dir.join("track.h");
    let driver = dir.join("driver.c");
    let ll = dir.join("fixture.ll");
    let bin = dir.join("fixture");
    fs::write(
        &header,
        r#"
        #include <stdlib.h>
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
    fs::write(
        &driver,
        r#"
        #include <assert.h>
        #undef malloc
        #undef free
        int live;
        void *tracked_malloc(size_t n) { return count(malloc(n)); }
        void tracked_free(void *p) { if (p) --live; free(p); }
        extern double __naxus_user_main(void);
        int main(void) {
            assert(__naxus_user_main() == 0.0);
            assert(live == 0);
        }
    "#,
    )
    .unwrap();
    let program = load_program(&dir.join("main.nx")).unwrap();
    let ir = emit_module(&program, DiStorage::Arena)
        .unwrap()
        .replace("@main(", "@unused_entry(")
        .replace("@malloc(", "@tracked_malloc(")
        .replace("@free(", "@tracked_free(");
    assert!(ir.contains("call ptr @naxus_json_decode_list_Item("));
    assert!(ir.contains("define ptr @naxus_json_list_fill_Item("));
    assert!(!ir.contains("naxus_pg_list_fill_"));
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
            .args(["-fsanitize=address", "-Wno-override-module", "-include"])
            .arg(&header)
            .arg(&ll)
            .arg(&driver)
            .args([
                "runtime/naxus_rt.c",
                "runtime/naxus_json.c",
                "runtime/naxus_list.c",
                "runtime/naxus_map.c",
            ])
            .arg("-o")
            .arg(&bin)
            .status()
            .unwrap()
            .success(),
        "clang"
    );
    let output = Command::new(&bin).output().unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    fs::remove_dir_all(dir).unwrap();
}
