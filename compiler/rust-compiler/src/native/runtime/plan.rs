//! Pure selection from the compiler's LLVM declarations and async calls.
//! Keep unknown opcodes conservative. See scripts/architecture/test-runtime.py.
use std::collections::BTreeSet;

#[derive(Debug, PartialEq)]
pub(super) enum Input {
    Unit(&'static str),
    Source(&'static str),
    Flag(&'static str),
    OpenSsl,
    Libpq,
}

pub(super) fn select(ir: &str, test: bool) -> Result<Vec<Input>, String> {
    let mut names = BTreeSet::new();
    let mut test_http = false;
    let mut codecs = false;
    let mut operations = BTreeSet::new();
    for line in ir.lines() {
        // Legacy IR has no checked variant set. A zero immediate is the
        // direct UTF-8 ABI. Retain the full adapter for a runtime argument.
        if line.contains("call ") && line.contains("@nx_io_") {
            for name in ["open_text", "write_text", "encode", "decode"] {
                if let Some((_, args)) = line.split_once(&format!("@nx_io_{name}(")) {
                    let slot = if matches!(name, "write_text" | "decode") {
                        2
                    } else {
                        1
                    };
                    let tag = args.split(')').next().and_then(|s| s.split(',').nth(slot));
                    codecs |= tag.map(str::trim) != Some("i64 0");
                }
            }
        }
        if test && line.contains("call ") && line.contains("@nx_test_get(") {
            test_http = true;
        }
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
        units.extend(["ws", "digest_openssl"]);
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
        } else if let Some(symbol) = name.strip_prefix("nx_sys_") {
            let unit = match symbol.split('_').next().unwrap_or_default() {
                "child" => "child",
                "entries" => "entries",
                "environment" => "environment",
                "temporary" => "temporary",
                "lines" => "lines",
                "transfer" => "transfer",
                "words" => "words",
                "batch" => "batch",
                "verified" => "verified",
                "jobs" => "jobs",
                "clock" => "clock",
                "metadata" => "metadata",
                "streams" => "streams",
                "scratch" => "scratch",
                "pipes" => "pipes",
                "loopback" => "loopback",
                "capture" => "capture",
                "interrupt" => "interrupt",
                _ => return Err(format!("unrecognized standard call: {name}")),
            };
            if matches!(unit, "pipes" | "loopback" | "capture") {
                units.insert("interrupt");
            }
            units.insert(if unit == "scratch" { "rt" } else { "core" });
            units.insert(unit);
        } else if name.starts_with("nx_llvm_") {
            units.insert("llvm");
        } else if name.starts_with("nx_sha256_") {
            units.extend(["sha256", "core"]);
        } else if *name == "nx_path_kind" {
            units.extend(["file_kind", "core"]);
        } else if name.starts_with("nx_bootstrap_") {
            units.insert("bootstrap");
        } else if name.starts_with("nx_path_") {
            units.extend(["path", "core"]);
        } else if name.starts_with("nx_process_") {
            units.extend(["process", "core"]);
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
    let mut inputs = Vec::new();
    if test_http {
        inputs.extend([Input::Flag("-DNX_TEST_HTTP"), Input::Flag("-lcurl")]);
    }
    if codecs {
        units.extend(["io", "utf16le_iconv", "utf16be_iconv", "cp932_iconv"]);
    }
    inputs.extend(units.iter().copied().map(Input::Unit));
    if codecs {
        inputs.push(Input::Flag("-DNX_LEGACY_CODECS"));
        if cfg!(target_os = "macos") {
            inputs.push(Input::Flag("-liconv"));
        }
    }
    if units.contains("async") {
        inputs.push(Input::Flag("-DNX_ASYNC_EVENTS"));
        if !operations.is_empty()
            && operations
                .iter()
                .all(|op| matches!(op, 1..=21 | 34 | 35 | 99))
        {
            let uses = |codes: &[i32]| codes.iter().any(|v| operations.contains(v));
            if !uses(&[34, 35]) {
                inputs.push(Input::Flag("-DNX_NO_REACTIVE"));
            }
            if !uses(&[4]) {
                inputs.push(Input::Flag("-DNX_ASYNC_LINES=0"));
            }
            if !network && !uses(&[2, 3, 4]) {
                inputs.push(Input::Flag("-DNX_ASYNC_FILES=0"));
            }
            if !network && !uses(&[5, 6]) {
                inputs.push(Input::Flag("-DNX_ASYNC_SOCKETS=0"));
            }
        }
    }
    if network {
        inputs.push(Input::Flag("-DNX_ASYNC_NET"));
    }
    let tls = has("nx_web_tls");
    if tls {
        inputs.push(Input::Flag("-DNX_WEB_TLS"));
    }
    if tls || ws || has("nx_async_tls") {
        if has("nx_async_tls") {
            inputs.push(Input::Flag("-DNX_ASYNC_TLS"));
        }
        inputs.push(Input::OpenSsl);
        if tls || has("nx_async_tls") {
            inputs.push(Input::Flag("-lssl"));
        }
        inputs.push(Input::Flag("-lcrypto"));
    }
    if binary {
        inputs.push(Input::Flag("-DNX_WS_BINARY"));
    }
    if web {
        inputs.push(Input::Flag("-DNX_WEB"));
        inputs.push(Input::Source("runtime/naxus_switch.S"));
    }
    if web || units.contains("threads") || units.contains("async") {
        inputs.push(Input::Flag("-pthread"));
    }
    let pool = prefix("nxpq_");
    if pool && !web {
        return Err("非同期 PostgreSQL には HTTP リクエストが必要です".into());
    }
    if pool {
        inputs.push(Input::Flag("-DNX_WEB_POOL"));
        inputs.push(Input::Source("packages/@naxus/orm/async/pool.c"));
    }
    if pool || prefix("PQ") {
        inputs.push(Input::Libpq);
    }
    Ok(inputs)
}

#[cfg(test)]
#[path = "plan.test.rs"]
mod tests;
