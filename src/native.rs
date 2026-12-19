//! Select C runtime units from declarations in the compiler's own LLVM IR.
//! Keep in sync with scripts/split_build.py (tested by scripts/test-m25.py).
use std::{
    collections::BTreeSet,
    env, fs,
    path::{Path, PathBuf},
    process::Command,
};

fn compiler() -> Command {
    if let Some(cc) = env::var_os("CC").filter(|s| !s.is_empty()) {
        return Command::new(cc);
    }
    if cfg!(target_os = "macos") {
        let mut cmd = Command::new("xcrun");
        cmd.args(["--sdk", "macosx", "clang"]);
        cmd
    } else {
        Command::new("clang")
    }
}

fn sdk() -> Result<PathBuf, String> {
    naxus_syntax::load::sdk_root().ok_or_else(|| {
        "runtime/naxus_rt.c がありません。mise のインストールを確認してください".into()
    })
}

pub fn doctor() -> Result<(), String> {
    let root = sdk()?;
    for file in [
        "packages/@naxus/http/http-router.nx",
        "packages/@naxus/app/module.nx",
        "runtime/naxus_core.c",
    ] {
        if !root.join(file).is_file() {
            return Err(format!("SDK に {file} がありません"));
        }
    }
    #[cfg(all(target_os = "macos", target_arch = "aarch64"))]
    crate::llvm::doctor(&root)?;
    let output = compiler()
        .arg("--version")
        .output()
        .map_err(|e| format!("clang: {e}"))?;
    if !output.status.success() {
        return Err(String::from_utf8_lossy(&output.stderr).into_owned());
    }
    println!(
        "naxus {}\nSDK {}\n{}\ndoctor: OK",
        env!("CARGO_PKG_VERSION"),
        root.display(),
        String::from_utf8_lossy(&output.stdout)
            .lines()
            .next()
            .unwrap_or("clang")
    );
    Ok(())
}

fn pg_config(arg: &str) -> Result<String, String> {
    let output = Command::new("pg_config")
        .arg(arg)
        .output()
        .map_err(|e| format!("pg_config (libpq): {e}"))?;
    if !output.status.success() {
        return Err(format!("pg_config {arg} failed"));
    }
    Ok(String::from_utf8_lossy(&output.stdout).trim().to_string())
}

fn runtime(cmd: &mut Command, root: &Path, ir: &str) -> Result<(), String> {
    let mut names = BTreeSet::new();
    let mut operations = BTreeSet::new();
    for line in ir.lines() {
        if line.starts_with("declare ") {
            if let Some((_, decl)) = line.split_once('@')
                && let Some((name, _)) = decl.split_once('(')
            {
                names.insert(name);
            }
        } else if let Some((_, args)) = line.split_once("@nx_async_cmd(") {
            // Unknown opcodes retain all drivers.
            let op = args
                .split(',')
                .nth(1)
                .and_then(|v| v.trim().strip_prefix("i32 "))
                .and_then(|v| v.parse::<i32>().ok());
            operations.insert(op.unwrap_or(-1));
        }
    }
    let has = |name: &str| names.contains(name);
    let prefix = |name: &str| names.iter().any(|s| s.starts_with(name));
    let mut units = BTreeSet::new();
    let web = has("nx_web_serve");
    let ws = prefix("nx_ws_");
    let binary = has("nx_ws_bytes") || has("nx_ws_send_bytes");
    let network = has("nx_async_net") || has("nx_async_tls");
    if web {
        units.extend(["web", "map", "core"]);
    }
    if ws {
        units.insert("ws");
    }
    if prefix("nx_sse_") {
        units.insert("sse");
    }
    if binary || network {
        units.insert("list");
    }
    for name in &names {
        if let Some(family) = name
            .strip_prefix("naxus_")
            .and_then(|s| s.split('_').next())
        {
            let deps: &[&str] = match family {
                "json" => &["json", "list", "map", "rt"],
                "http" => &["http", "map", "core"],
                "list" => &["list", "core"],
                "map" => &["map"],
                "kv" => &["kv"],
                "pool" | "arena" | "region" | "frame" => &["memory"],
                "decimal" => &["rt"],
                "print" | "console" | "report" => &["console"],
                "threads" => &["threads"],
                _ => &["core"],
            };
            units.extend(deps.iter().copied());
        } else if name.starts_with("nx_async_") {
            units.extend(["async", "core"]);
        } else if name.starts_with("nx_io_") {
            units.extend(["io", "core"]);
        } else if name.starts_with("nx_rx_") {
            units.insert(if matches!(*name, "nx_rx_step" | "nx_rx_reset") {
                "rx_pool"
            } else {
                "reactive"
            });
        }
    }
    if units.contains("rt") {
        units.remove("console");
        units.remove("core");
    }
    for unit in &units {
        cmd.arg(root.join(format!("runtime/naxus_{unit}.c")));
    }
    if cfg!(target_os = "macos") && units.contains("io") {
        cmd.arg("-liconv");
    }
    if units.contains("async") {
        cmd.arg("-DNX_ASYNC_EVENTS");
        if !operations.is_empty()
            && operations
                .iter()
                .all(|op| matches!(op, 1..=21 | 34 | 35 | 99))
        {
            let uses = |codes: &[i32]| codes.iter().any(|v| operations.contains(v));
            if !uses(&[34, 35]) {
                cmd.arg("-DNX_NO_REACTIVE");
            }
            if !uses(&[4]) {
                cmd.arg("-DNX_ASYNC_LINES=0");
            }
            if !network && !uses(&[2, 3, 4]) {
                cmd.arg("-DNX_ASYNC_FILES=0");
            }
            if !network && !uses(&[5, 6]) {
                cmd.arg("-DNX_ASYNC_SOCKETS=0");
            }
        }
    }
    if network {
        cmd.arg("-DNX_ASYNC_NET");
    }
    let tls = has("nx_web_tls");
    if tls {
        cmd.arg("-DNX_WEB_TLS");
    }
    if tls || ws || has("nx_async_tls") {
        if has("nx_async_tls") {
            cmd.arg("-DNX_ASYNC_TLS");
        }
        let prefix = env::var_os("OPENSSL_DIR").map(PathBuf::from).or_else(|| {
            if !cfg!(target_os = "macos") {
                return None;
            }
            ["/opt/homebrew/opt/openssl@3", "/usr/local/opt/openssl@3"]
                .into_iter()
                .map(PathBuf::from)
                .find(|p| p.is_dir())
        });
        if let Some(dir) = prefix {
            cmd.arg("-I")
                .arg(dir.join("include"))
                .arg("-L")
                .arg(dir.join("lib"));
        }
        if tls || has("nx_async_tls") {
            cmd.arg("-lssl");
        }
        cmd.arg("-lcrypto");
    }
    if binary {
        cmd.arg("-DNX_WS_BINARY");
    }
    if web {
        cmd.arg("-DNX_WEB").arg(root.join("runtime/naxus_switch.S"));
    }
    if web || units.contains("threads") || units.contains("async") {
        cmd.arg("-pthread");
    }
    let pool = prefix("nxpq_");
    if pool && !web {
        return Err("非同期 PostgreSQL には HTTP リクエストが必要です".into());
    }
    if pool {
        cmd.arg("-DNX_WEB_POOL")
            .arg(root.join("packages/@naxus/orm/async/pool.c"));
    }
    if pool || prefix("PQ") {
        cmd.arg("-I")
            .arg(pg_config("--includedir")?)
            .arg("-L")
            .arg(pg_config("--libdir")?)
            .arg("-lpq");
    }
    Ok(())
}

pub fn link(
    ir: &Path,
    bin: &Path,
    release: bool,
    level: u8,
    extra: &[PathBuf],
) -> Result<(), String> {
    let mut cmd = compiler();
    cmd.arg(format!("-O{level}"));
    if !release {
        cmd.arg("-g");
    }
    let root = sdk()?;
    #[cfg(all(target_os = "macos", target_arch = "aarch64"))]
    {
        let object = ir.with_extension("o");
        crate::llvm::emit(&root, ir, &object, level)?;
        cmd.arg(object);
    }
    #[cfg(not(all(target_os = "macos", target_arch = "aarch64")))]
    cmd.arg("-Wno-override-module").arg(ir);
    cmd.args(extra);
    let source = fs::read_to_string(ir).map_err(|e| e.to_string())?;
    if extra
        .iter()
        .any(|file| file == &root.join("runtime/naxus_test.c"))
        && source
            .lines()
            .any(|line| line.contains("call ") && line.contains("@nx_test_get("))
    {
        cmd.arg("-DNX_TEST_HTTP").arg("-lcurl");
    }
    runtime(&mut cmd, &root, &source)?;
    let status = cmd
        .arg("-o")
        .arg(bin)
        .status()
        .map_err(|e| format!("clang: {e}"))?;
    if !status.success() {
        return Err(format!("ネイティブビルド失敗 ({status})"));
    }
    Ok(())
}
