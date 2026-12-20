use std::{
    fs,
    path::PathBuf,
    process::{Command, Output},
};

struct Workspace(PathBuf);

impl Workspace {
    fn new(case: &str) -> Self {
        let dir = std::env::temp_dir().join(format!("naxus-project-{case}-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        Self(dir)
    }
    fn cli(&self, args: &[&str]) -> Output {
        Command::new(env!("CARGO_BIN_EXE_naxus"))
            .current_dir(&self.0)
            .args(args)
            .output()
            .unwrap()
    }
    fn reject(&self, args: &[&str], needle: &str) {
        let result = self.cli(args);
        assert!(!result.status.success(), "{args:?}");
        let err = String::from_utf8_lossy(&result.stderr);
        assert!(err.contains(needle), "{err}");
    }
}
impl Drop for Workspace {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn project_manifest_and_legacy_file_mode() {
    let w = Workspace::new("manifest");
    fs::write(w.0.join("main.nx"), "class App { run() {return 0.0;} }").unwrap();
    let manifest = w.0.join("naxus.toml");
    for (text, error) in [
        ("[project", "naxus.toml"),
        ("name='hello'\nversion='1'\nentry='../main.nx'", "entry"),
        ("name='../bad'\nversion='1'", "プロジェクト名"),
        ("name='hello'\nversion='1'\nextra=2", "extra"),
    ] {
        fs::write(&manifest, text).unwrap();
        w.reject(&["check"], error);
        assert!(w.cli(&["check", "main.nx"]).status.success());
    }
    assert!(!w.0.join("out").exists());
    w.reject(&["run", "--bad"], "--bad");
    w.reject(&["build", "--release", "--release"], "--release");
}

#[test]
fn new_never_replaces_existing_paths() {
    let w = Workspace::new("new");
    w.reject(&["new", "../other"], "プロジェクト名");
    assert!(w.cli(&["new", "my-app"]).status.success());
    let file = w.0.join("my-app/src/main.nx");
    fs::write(&file, "user code").unwrap();
    assert!(!w.cli(&["new", "my-app"]).status.success());
    assert_eq!(fs::read_to_string(file).unwrap(), "user code");
    assert_eq!(
        String::from_utf8(w.cli(&["--version"]).stdout)
            .unwrap()
            .trim(),
        concat!("naxus ", env!("CARGO_PKG_VERSION"))
    );
}

#[cfg(unix)]
#[test]
fn project_rejects_symlink_escape() {
    use std::os::unix::fs::symlink;
    let w = Workspace::new("symlink");
    fs::write(w.0.join("naxus.toml"), "name='app'\nversion='1'").unwrap();
    fs::write(w.0.join("main.nx"), "class App { run() {return 0.0;} }").unwrap();
    symlink(&w.0, w.0.join("out")).unwrap();
    w.reject(&["clean"], "シンボリックリンク");
    w.reject(&["build"], "シンボリックリンク");
}

#[test]
fn shared_manifest_and_entry_selection() {
    let w = Workspace::new("paths");
    let config = w.0.join("naxus.toml");
    let base = "name='demo'\nversion='1.0.0'\n";
    fs::create_dir(w.0.join("src")).unwrap();
    fs::write(w.0.join("src/main.nx"), "class App { run() {return 0.0;} }").unwrap();
    for (extra, error) in [
        ("[project]", "project"),
        ("[build.test]\noptimization=2", "test"),
        ("[build.debug]\noptimization=4", "optimization"),
        ("[build.release]\noutput='../escape'", "output"),
        ("[paths]\n'@naxus'='./src'", "@naxus"),
        ("[paths]\nfoo='src'\n[dependencies]\nfoo='1'", "foo"),
        ("[dependencies]\nfoo='../src'", "foo"),
        (
            "[dependencies]\nfoo='1'\n[dev-dependencies]\nfoo='2'",
            "foo",
        ),
        ("[dependencies]\n'@naxus/http'='1'", "@naxus"),
    ] {
        fs::write(&config, format!("{base}{extra}")).unwrap();
        w.reject(&["check"], error);
    }
    fs::write(&config, base).unwrap();
    assert!(w.cli(&["check"]).status.success());
    fs::write(w.0.join("main.nx"), "invalid file").unwrap();
    w.reject(&["check"], "entry");
    fs::write(&config,format!("{base}entry='src/main.nx'\n[build]\noutput='dist'\noptimization=1\n[build.release]\noptimization=3")).unwrap();
    assert!(w.cli(&["check"]).status.success());
    let p = naxus_syntax::manifest::Project::discover(&w.0)
        .unwrap()
        .unwrap();
    assert_eq!(p.profile(false), (std::path::Path::new("dist"), 1));
    assert_eq!(p.profile(true), (std::path::Path::new("dist"), 3));
}

#[test]
fn test_code_is_isolated_from_application_imports() {
    let w = Workspace::new("isolation");
    let src = w.0.join("src");
    fs::create_dir(&src).unwrap();
    fs::write(
        w.0.join("naxus.toml"),
        "name='demo'\nversion='1'\n[paths]\n'@app'='src'\n[dev-dependencies]\nfaker='2'",
    )
    .unwrap();
    let main = src.join("main.nx");
    fs::write(src.join("item.nx"), "class Item {}").unwrap();
    fs::write(src.join("item.test.nx"), "invalid suite").unwrap();
    for (path, needle) in [
        ("@app/../item", "不正なパス"),
        ("@application/item", "未定義"),
        ("@naxus/test", "テスト専用"),
        ("faker/tool", "テスト専用"),
        ("./item.test.nx", "テストファイル"),
    ] {
        fs::write(
            &main,
            format!("import {{ Item }} from '{path}'; class App {{run(){{return 0.0;}}}}"),
        )
        .unwrap();
        w.reject(&["check"], needle);
    }
    fs::write(&main,"import { Item } from '@app/item'; class App {constructor(private item: Item) {} run(){return 0.0;}}").unwrap();
    assert!(w.cli(&["check"]).status.success());
    fs::write(
        src.join("item.test.nx"),
        "import { Test } from '@naxus/test'; class ItemTest { @Test() checks() {} }",
    )
    .unwrap();
    assert!(w.cli(&["test", "--list"]).status.success());
    w.reject(&["test", "--jobs", "0"], "--jobs");
    w.reject(&["spec", "--coverage"], "--coverage");
    fs::rename(src.join("item.test.nx"), src.join("item.spec.nx")).unwrap();
    w.reject(&["test"], "spec/**/*");
}

#[test]
fn http_template_has_a_service_and_both_test_kinds() {
    let w = Workspace::new("http");
    w.reject(&["new", "bad", "--template", "unknown"], "--template http");
    assert!(!w.0.join("bad").exists());
    let args = ["new", "my-api", "--template", "http"];
    assert!(w.cli(&args).status.success());
    let root = w.0.join("my-api");
    for name in [
        "naxus.toml",
        "src/main.nx",
        "src/health-service.test.nx",
        "spec/health.spec.nx",
    ] {
        assert!(root.join(name).is_file());
    }
    assert!(
        fs::read_to_string(root.join("src/http-config.nx"))
            .unwrap()
            .contains("127.0.0.1")
    );
    fs::write(root.join("src/main.nx"), "keep").unwrap();
    assert!(!w.cli(&args).status.success());
    assert_eq!(
        fs::read_to_string(root.join("src/main.nx")).unwrap(),
        "keep"
    );
}

#[test]
fn list_only_needs_the_sources_and_respects_suite_order() {
    let w = Workspace::new("list-only");
    assert!(w.cli(&["new", "example"]).status.success());
    let root = w.0.join("example");
    let result = Command::new(env!("CARGO_BIN_EXE_naxus"))
        .current_dir(&root)
        .env("TMPDIR", root.join("missing"))
        .env("CC", root.join("missing-cc"))
        .args(["test", "--all", "--list", "--json"])
        .output()
        .unwrap();
    assert!(result.status.success(), "{result:?}");
    let cases = String::from_utf8(result.stdout).unwrap();
    let unit = cases.find("src/greeting-service.test.nx").unwrap();
    let spec = cases.find("spec/greeting.spec.nx").unwrap();
    assert!(unit < spec);
    assert!(!root.join("out").exists());
}
