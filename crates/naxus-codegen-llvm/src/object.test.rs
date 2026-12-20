use crate::{DiStorage, emit_module};
use naxus_syntax::load_program;
use std::{fs, process::Command};

const MAIN: &str = r#"
import { CounterFactory } from './counter-factory.nx';
import { Point } from './point.nx';
import { Scorer } from './scorer.nx';
import { Tally } from './tally.nx';
import { Counter } from './counter.nx';

class App {
  constructor(private factory: CounterFactory, private scorer: Scorer) {}

  pick(flag: double): Counter {
    let a = this.factory.make("a");
    let b = this.factory.make("b");
    if (flag > 0.0) {
      return a;
    }
    if (flag < 0.0) {
      return b;
    }
    return this.factory.make("c");
  }

  run() {
    let sum = 0.0;
    for (let i = 0; i < 3; i = i + 1) {
      let c = this.factory.make("draft");
      c.add(2.0).rename("x").rename("y");
      let moved = c;
      let t = new Tally { counter: moved, origin: new Point { x: 1.0, y: 0.0 }, scorer: this.scorer };
      sum = sum + t.bump().score();
      sum = sum + this.factory.make("tmp").add(1.0).total();
      console.log(this.pick(1.0).name());
      console.log(this.pick(-1.0).name());
      console.log(this.pick(0.0).name());
      new Tally { counter: this.factory.make("z"), origin: new Point { x: 0.0, y: 0.0 }, scorer: this.scorer };
    }
    return sum;
  }
}
"#;

fn fixture_dir(name: &str) -> std::path::PathBuf {
    let dir = std::env::temp_dir().join(format!("naxus-{name}-{}", std::process::id()));
    fs::create_dir_all(&dir).unwrap();
    for entry in fs::read_dir(crate::workspace().join("examples/object")).unwrap() {
        let path = entry.unwrap().path();
        fs::copy(&path, dir.join(path.file_name().unwrap())).unwrap();
    }
    fs::write(dir.join("main.nx"), MAIN).unwrap();
    dir
}

#[test]
fn object_drop_releases_nested_owned_fields() {
    let dir = fixture_dir("object-ir");
    let ir = emit_module(
        &load_program(&dir.join("main.nx")).unwrap(),
        DiStorage::Arena,
    )
    .unwrap();
    assert!(ir.contains("define internal void @naxus_drop_object_Tally(ptr %obj)"));
    assert!(ir.contains("call void @naxus_drop_object_Counter(ptr %value."));
    assert!(!ir.contains("@naxus_drop_fields_obj."));
    fs::remove_dir_all(dir).unwrap();
}

#[test]
#[ignore = "requires clang with AddressSanitizer"]
fn balanced_allocations_with_moves_chains_and_branches() {
    let dir = fixture_dir("object-asan");
    let header = dir.join("track.h");
    let driver = dir.join("driver.c");
    let ll = dir.join("fixture.ll");
    let bin = dir.join("fixture");
    fs::write(
        &header,
        r#"
        #include <stdlib.h>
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
            assert(__naxus_user_main() == 24.0);
            assert(live == 0);
        }
    "#,
    )
    .unwrap();
    let program = load_program(&dir.join("main.nx")).unwrap();
    for mode in [DiStorage::Arena, DiStorage::Stack] {
        let ir = emit_module(&program, mode)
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
            cc.current_dir(crate::workspace())
                .args(["-fsanitize=address", "-Wno-override-module", "-include"])
                .arg(&header)
                .arg(&ll)
                .arg(&driver)
                .args(["runtime/naxus_rt.c", "runtime/naxus_map.c"])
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
        assert_eq!(output.stdout, b"a\nb\nc\n".repeat(3));
    }
    fs::remove_dir_all(dir).unwrap();
}

#[test]
fn backend_layouts_only_copy_when_adding_object_types() {
    use std::borrow::Cow;
    for name in ["numeric", "object"] {
        let path = crate::workspace()
            .join("examples")
            .join(name)
            .join("main.nx");
        let checked = naxus_syntax::analysis::analyze_file(&path, |_| {}, |_| {}).unwrap();
        let original = checked.lowered();
        let layouts = super::with_object_layouts(original);
        assert_eq!(matches!(layouts, Cow::Borrowed(_)), name == "numeric");
        assert_eq!(
            layouts.structs.len() > original.structs.len(),
            name == "object"
        );
        assert!(!original.structs.keys().any(|n| n.starts_with("obj.")));
    }
}
