//! 一時プロジェクト用ヘルパ（統合テスト）。

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};

pub struct TempNx {
    pub dir: PathBuf,
}

impl TempNx {
    pub fn new(label: &str) -> Self {
        static NEXT_PROJECT: AtomicUsize = AtomicUsize::new(0);
        let dir = std::env::temp_dir().join(format!(
            "naxus-syntax-test-{}-{}-{}-{}",
            label,
            std::process::id(),
            NEXT_PROJECT.fetch_add(1, Ordering::Relaxed),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_nanos())
                .unwrap_or(0)
        ));
        std::fs::create_dir(&dir).expect("create unique temp dir");
        Self { dir }
    }

    pub fn write(&self, rel: &str, source: &str) -> PathBuf {
        let path = self.dir.join(rel);
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent).expect("create parent");
        }
        std::fs::write(&path, source).expect("write nx file");
        path
    }

    pub fn main_path(&self) -> PathBuf {
        self.dir.join("main.nx")
    }
}

impl Drop for TempNx {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.dir);
    }
}

/// 部分文字列をすべて含むことを明示する。
pub fn assert_err_contains(err: &str, needles: &[&str]) {
    for needle in needles {
        assert!(
            err.contains(needle),
            "error should contain {needle:?}\nfull message:\n{err}"
        );
    }
}

pub fn assert_load_err(main: &Path, needles: &[&str]) -> String {
    let err = naxus_syntax::load_program(main).expect_err("expected load_program to fail");
    assert_err_contains(&err, needles);
    err
}

pub fn assert_check_err(main: &Path, needles: &[&str]) -> String {
    use naxus_syntax::{check, load_program, resolve};
    let program = load_program(main).expect("load should succeed for check test");
    let mut di = resolve(&program).expect("resolve should succeed for check test");
    let err = check(&mut di).expect_err("expected check to fail");
    let msg = err.to_string();
    assert_err_contains(&msg, needles);
    msg
}

pub fn assert_check_ok(main: &Path) {
    use naxus_syntax::{check, load_program, resolve};
    let program = load_program(main).expect("load should succeed for check test");
    let mut di = resolve(&program).expect("resolve should succeed for check test");
    check(&mut di).expect("expected check to pass");
}
