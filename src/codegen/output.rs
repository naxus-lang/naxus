//! Follow definitions, including address-taken callbacks, before unit imports
//! are materialized. Only the compiler's own unquoted IR is accepted here.
use super::{
    units::{self, Unit, symbols},
    *,
};
use std::collections::{HashMap, HashSet};

#[derive(Default, Clone, Copy, PartialEq)]
enum Entry {
    #[default]
    Main,
    Host,
    Bare,
}
#[derive(Default, Clone, Copy)]
pub struct Output {
    entry: Entry,
    none: bool,
    strict: bool,
    clock: bool,
}
impl Output {
    pub fn parse(args: &[String]) -> Result<Self, String> {
        let mut out = Self::default();
        let mut args = args.iter().map(String::as_str);
        let mut seen = HashSet::new();
        while let Some(a) = args.next() {
            if !seen.insert(a) {
                return Err(format!("オプションが重複しています: {a}"));
            }
            match a {
                "--entry" => {
                    out.entry = match args.next() {
                        Some("host") => Entry::Host,
                        Some("main") => Entry::Main,
                        Some("baremetal") => Entry::Bare,
                        _ => return Err("--entry main|host|baremetal".into()),
                    }
                }
                "--runtime" => {
                    out.none = match args.next() {
                        Some("none") => true,
                        Some("auto") => false,
                        _ => return Err("--runtime auto|none".into()),
                    }
                }
                "--async-driver" if args.next().is_some_and(|v| v == "clock") => out.clock = true,
                "--no-extern" => out.strict = true,
                "--emit-units" | "--partition" | "--parse-jobs" | "-o" | "--output" => {
                    args.next().ok_or_else(|| format!("{a} に値が必要です"))?;
                }
                "--incremental" | "--di-stack" => {}
                _ => return Err(format!("不明なオプション: {a}")),
            }
        }
        if out.clock && (out.strict || out.entry == Entry::Main) {
            return Err(
                "--async-driver clock は外部時計を提供する host / baremetal で使ってください"
                    .into(),
            );
        }
        if out.entry == Entry::Bare {
            out.none = true;
        }
        Ok(out)
    }
    pub fn key(self) -> u8 {
        self.entry as u8
            | (self.none as u8) << 2
            | (self.strict as u8) << 3
            | (self.clock as u8) << 4
    }
    pub fn stack(self) -> bool {
        self.strict || self.entry == Entry::Bare
    }
    pub(super) fn host(self) -> bool {
        self.entry != Entry::Main
    }
    pub(super) fn header(self) -> Result<&'static str, String> {
        if self.entry == Entry::Bare {
            Ok(
                "target datalayout = \"e-m:e-p270:32:32-p271:32:32-p272:64:64-i8:8:32-i16:16:32-i64:64-i128:128-n32:64-S128-Fn32\"\ntarget triple = \"aarch64-unknown-none-elf\"\n",
            )
        } else {
            target_header()
        }
    }
    pub(super) fn validate(self, di: &ResolvedDi) -> Result<(), String> {
        for (name, f) in &di.extern_fns {
            if self.entry == Entry::Bare
                && name == "nx_uart_write"
                && (f.c_abi
                    || f.params.len() != 1
                    || f.params[0].type_name != "string"
                    || !matches!(extern_return_type(di, f), Ok(ValType::Void)))
            {
                return Err("virt では extern function nx_uart_write(text: string): void を使用してください".into());
            }
            if matches!(
                name.as_str(),
                "main"
                    | "__naxus_user_main"
                    | "naxus_run"
                    | "_start"
                    | "nx_async_runtime_enter"
                    | "nx_async_runtime_leave"
            ) {
                return Err(format!("予約された入口と外部シンボルが衝突します: {name}"));
            }
            if self.entry == Entry::Bare
                && f.c_abi
                && (f
                    .params
                    .iter()
                    .any(|p| di.structs.contains_key(&p.type_name))
                    || matches!(extern_return_type(di, f), Ok(ValType::Struct(_))))
            {
                return Err("baremetal の構造体 C ABI は未対応です".into());
            }
        }
        Ok(())
    }
    pub(super) fn prologue(self) -> String {
        if self.host() {
            "define i32 @naxus_run(ptr %out) {\nentry:\n  %null = icmp eq ptr %out, null\n  br i1 %null, label %invalid, label %start\ninvalid:\n  ret i32 -1\nstart:\n  %status = alloca i32\n  store i32 0, ptr %status\n".into()
        } else {
            "define double @__naxus_user_main() {\nentry:\n".into()
        }
    }
    pub(super) fn epilogue(self) -> &'static str {
        if self.host() {
            "  %code = load i32, ptr %status\n  %ok = icmp eq i32 %code, 0\n  br i1 %ok, label %publish, label %done\npublish:\n  store double %ret, ptr %out\n  br label %done\ndone:\n  ret i32 %code\n}\n"
        } else {
            "  ret double %ret\n}\n"
        }
    }
    fn check_contracts(self, di: &ResolvedDi, graph: &HashMap<&str, &str>) -> Result<(), String> {
        for c in di.classes.values() {
            for m in &c.methods {
                for d in c.decorators.iter().chain(&m.decorators) {
                    let Some(effect) = di.decorator_artifacts.restrictions.get(&d.name) else {
                        continue;
                    };
                    let plain = method_symbol(&c.name, &m.name);
                    let entry = entry::symbol(di, &c.name, &m.name);
                    for symbol in [Some(&plain), (plain != entry).then_some(&entry)]
                        .into_iter()
                        .flatten()
                    {
                        if !graph.contains_key(symbol.as_str()) {
                            continue;
                        }
                        trace(graph, symbol, |sym| {
                            if self.allowed(effect, sym, di) {
                                Ok(())
                            } else {
                                Err(format!("@{}() の依存制約違反: {sym}", d.name))
                            }
                        })?;
                    }
                }
            }
        }
        Ok(())
    }

    fn allowed(self, effect: &str, sym: &str, di: &ResolvedDi) -> bool {
        if sym == "llvm.trap" || (sym == "nx_uart_write" && self.entry == Entry::Bare) {
            return true;
        }
        if effect == "runtime" {
            return !runtime_symbol(sym) && !di.extern_fns.contains_key(sym);
        }
        // Only audited leaf operations are accepted. Unknown FFI fails closed.
        match sym {
            "strlen"
            | "memcmp"
            | "memcpy"
            | "memset"
            | "naxus_string_eq"
            | "naxus_valid_utf8"
            | "naxus_string_length"
            | "naxus_string_bytes"
            | "naxus_string_byte_offset"
            | "naxus_string_scalar_index"
            | "naxus_string_code_point_at"
            | "naxus_string_starts_with"
            | "naxus_string_ends_with"
            | "naxus_string_index_of" => true,
            "naxus_string_free" | "free" => effect == "heap",
            _ => false,
        }
    }
    pub(super) fn finish(
        self,
        di: &ResolvedDi,
        header: &str,
        mut modules: Vec<Unit>,
    ) -> Result<Vec<String>, String> {
        let root = if self.host() { "naxus_run" } else { "main" };
        let defs = modules
            .iter()
            .map(|unit| functions(&unit.body))
            .collect::<Result<Vec<_>, _>>()?;
        let mut graph = HashMap::new();
        for functions in &defs {
            for &(name, body) in functions {
                if !body.starts_with("define ") {
                    continue;
                }
                if graph.insert(name, body).is_some() || di.extern_fns.contains_key(name) {
                    return Err(format!("関数定義が衝突しています: {name}"));
                }
            }
        }
        if !di.decorator_artifacts.restrictions.is_empty() {
            self.check_contracts(di, &graph)?;
        }
        let live = trace(&graph, root, |sym| {
            if self.clock && matches!(sym, "nx_async_net" | "nx_async_tls") {
                return Err("時計ドライバでは非同期 I/O を利用できません".into());
            }
            if self.clock && matches!(sym, "nx_async_cmd" | "nx_async_wake") {
                return Ok(());
            }

            if self.strict
                || (self.none && runtime_symbol(sym))
                || (self.entry == Entry::Bare && sym != "nx_uart_write")
            {
                return Err(format!("出力構成で禁止された外部依存: {sym}"));
            }
            if self.host()
                && (matches!(
                    sym,
                    "llvm.trap" | "abort" | "exit" | "naxus_string_substring"
                ) || [
                    "naxus_decimal_",
                    "naxus_list_",
                    "naxus_map_",
                    "naxus_json_",
                    "naxus_http_",
                    "nx_web_",
                    "nx_ws_",
                    "nx_sse_",
                    "nx_io_",
                ]
                .iter()
                .any(|p| sym.starts_with(p)))
            {
                return Err(format!("host で停止する経路: {sym}"));
            }
            Ok(())
        })?;
        // Only reachable file and resolver calls need a worker lifetime.
        // Keep it outside method cleanup, including on early/error returns.
        let workers = live.contains("nx_async_net")
            || live.contains("nx_async_tls")
            || (live.contains("nx_async_cmd")
                && !self.clock
                && live.iter().filter_map(|name| graph.get(name)).any(|body| {
                    body.lines()
                        .filter_map(async_opcode)
                        .any(|op| matches!(op, "2" | "3" | "4"))
                }));
        let mut kept = Vec::with_capacity(modules.len());
        for (unit, functions) in modules.iter().zip(defs) {
            let mut body = String::with_capacity(unit.body.len());
            for (name, func) in functions {
                if !func.starts_with("define ") {
                    for line in func.lines() {
                        if !line.starts_with("declare ") || symbols(line).any(|s| live.contains(s))
                        {
                            body.push_str(line);
                            body.push('\n');
                        }
                    }
                    continue;
                }
                if !live.contains(name) {
                    continue;
                }
                if self.clock {
                    for op in func.lines().filter_map(async_opcode) {
                        if !matches!(
                            op,
                            "1" | "7"
                                | "8"
                                | "9"
                                | "10"
                                | "11"
                                | "12"
                                | "16"
                                | "17"
                                | "18"
                                | "21"
                                | "35"
                                | "99"
                        ) {
                            return Err("時計ドライバでは非同期 I/O を利用できません".into());
                        }
                    }
                }
                if workers && name == root {
                    for line in func.lines() {
                        if line.trim_start().starts_with("ret i32 ") {
                            body.push_str("  call void @nx_async_runtime_leave()\n");
                        }
                        body.push_str(line);
                        body.push('\n');
                        if line == "entry:" {
                            body.push_str("  call void @nx_async_runtime_enter()\n");
                        }
                    }
                    continue;
                }
                if self.host() && name != root && !func.starts_with("define internal ") {
                    body.push_str("define internal ");
                    body.push_str(&func["define ".len()..]);
                } else {
                    body.push_str(func);
                }
                body.push('\n');
            }
            emit_string_literals(&mut body, &unit.literals, &live);
            kept.push(body);
        }
        let mut h = String::new();
        for line in header.lines() {
            if line.starts_with("declare ") && !symbols(line).any(|s| live.contains(s)) {
                continue;
            }
            h.push_str(line);
            h.push('\n');
        }
        if workers {
            h.push_str(
                "declare void @nx_async_runtime_enter()\ndeclare void @nx_async_runtime_leave()\n",
            );
        }
        for (u, b) in modules.iter_mut().zip(kept) {
            u.body = b;
        }
        if modules.len() == 1 {
            h.push_str(&modules[0].body);
            Ok(vec![h])
        } else {
            units::finish(&h, modules)
        }
    }
}

fn async_opcode(line: &str) -> Option<&str> {
    let (_, args) = line.split_once("@nx_async_cmd(")?;
    let (_, args) = args.split_once(", i32 ")?;
    Some(args.split_once(',')?.0)
}

fn runtime_symbol(name: &str) -> bool {
    name.starts_with("nx_web_")
        || name.starts_with("nx_ws_")
        || name.starts_with("nx_sse_")
        || name.starts_with("nx_rx_")
        || name.starts_with("naxus_")
        || name.starts_with("nx_io_")
        || name.starts_with("nx_async_")
}

fn functions(body: &str) -> Result<Vec<(&str, &str)>, String> {
    let mut defs = Vec::new();
    let mut rest = body.trim_start();
    while !rest.is_empty() {
        if !rest.starts_with("define ") {
            let end = rest.find("\ndefine ").map_or(rest.len(), |i| i + 1);
            defs.push(("", &rest[..end]));
            rest = &rest[end..];
            continue;
        }
        let end = rest.find("\n}").ok_or("閉じていない関数")? + 2;
        let (func, next) = rest.split_at(end);
        defs.push((symbols(func).next().ok_or("関数名がありません")?, func));
        rest = next.trim_start();
    }
    Ok(defs)
}
fn trace<'a>(
    graph: &HashMap<&'a str, &'a str>,
    root: &'a str,
    check: impl Fn(&str) -> Result<(), String>,
) -> Result<HashSet<&'a str>, String> {
    let mut live = HashSet::new();
    let mut todo = vec![root];
    let mut parent = HashMap::new();
    while let Some(name) = todo.pop() {
        if !live.insert(name) {
            continue;
        }
        if let Some(body) = graph.get(name) {
            for sym in symbols(body).skip(1) {
                if !live.contains(sym) {
                    parent.entry(sym).or_insert(name);
                    todo.push(sym)
                }
            }
        } else if !name.starts_with("naxus.str.")
            && (!name.starts_with("llvm.") || name == "llvm.trap")
            && let Err(e) = check(name)
        {
            let mut path = vec![name];
            while let Some(&p) = parent.get(path.last().unwrap()) {
                path.push(p);
            }
            path.reverse();
            return Err(format!("{e} ({})", path.join(" → ")));
        }
    }
    Ok(live)
}
