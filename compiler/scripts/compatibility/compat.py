"""Differential compiler survey. Execute only explicitly reviewed programs."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Lock

from scripts.bootstrap.channel_close import DRAIN
from scripts.bootstrap.instrument import instrument
from scripts.bootstrap.seed import ALPHA, snapshot
from scripts.bootstrap.fixtures_support import (
    copy_diagnostic, copy_graph, prepare_nested_routing, prepare_text_readers,
)
from scripts.self_hosting.fixture import example_target

ROOT = Path(__file__).resolve().parents[2]
PROFILES = ("rust", "debug", "release")
PROBES = {
    "threads/close": DRAIN + " return 0.0;",
    "diagnostics/unknown": "return missing;",
    "diagnostics/unicode": 'let s = "語"; return missing;',
    "diagnostics/order": "let n = missing; return other;",
    "types/annotation": "let n: int = true; return 0.0;",
    "types/duplicate": "let n = 1; let n = 2; return 0.0;",
    "types/condition": "if (1) { return 1.0; } return 0.0;",
    "types/no-return": "let n = 1;",
    "types/unreachable": "return 1.0; return 2.0;",
    "ownership/move": "let a = new List<int> {}; let b = a; return double(a.length());",
    "ownership/chain": "let a = new List<int> {}; a.add(41); let b = a; let c = b; c.add(1); return double(c[0] + c[1]);",
    "ownership/second": "let a = new List<int> {}; let b = a; let c = b; return double(b.length());",
    "diagnostics/multiline": 'let a = new Array<int, 3> {};\n  let label = "語"; return double(a[6 * 2]);',
    "diagnostics/annotation": 'let label = "語";\n    let flag: boolean = 3; return 0.0;',
    "diagnostics/console": 'console.trace("x"); return 0.0;',
    "diagnostics/pattern-duplicate": "let [x, x] = [2, 3]; return 0.0;",
    "diagnostics/pattern-length": "let [x] = [2, 3]; return 0.0;",
    "diagnostics/pattern-missing": "let {x} = {y: 2}; return 0.0;",
    "diagnostics/pattern-field": "let {x} = {x: 2, x: 3}; return 0.0;",
    "diagnostics/kv-type": 'Kv.set("x", 1); return 0.0;',
    "diagnostics/kv-count": 'Kv.get("x", "y"); return 0.0;',
    "diagnostics/entry-type": 'if (true) { return 3.0; } return "other";',
    "patterns/text": 'let [x, y] = ["first", "second"]; if (true) { return y; } return x;',
    "patterns/order": "let {b, a} = {a: 4.0, b: 2.0}; let [x, y] = [b, a]; return x * 10.0 + y;",
    "kv/snapshot": 'Kv.set("k", "old"); let old = Kv.get("k"); Kv.set("k", "new"); '
                   'console.log(Kv.get("k")); Kv.del("k"); return old;',
    "arrays/zero": "let a = new Array<int, 0> {}; return double(a.length());",
    "arrays/bounds": "let a = new Array<int, 3> {}; return double(a[3]);",
    "arrays/negative": "let a = new Array<int, 3> {}; return double(a[-1]);",
    "arrays/constant": "let a = new Array<int, 3> {}; a[1 - 2] = 5; return 0.0;",
    "arrays/length": "let a = new Array<int, 3> {}; a[a.length()] = 5; return 0.0;",
    "arrays/valid": "let a = new Array<int, 3> {}; a[a.length() - 1] = 5; return double(a[2]);",
    "arrays/dynamic": "let a = new Array<int, 3> {}; let i = 3; return double(a[i]);",
    "numeric/overflow": "return double(9223372036854775808);",
    "numeric/overflow-magnitude": "console.log(18446744073709551616); return 0.0;",
    "numeric/overflow-u64": "console.log(u64(9223372036854775808), u64(18446744073709551615)); return 0.0;",
    "numeric/divide": "return double(12 / 3);",
    "numeric/double": "return 2.0 * 3.0;",
    "numeric/nan": "if (0.0 / 0.0) { return 1.0; } return 2.0;",
    "numeric/predicates": "return (2.0 >= 2.0) + (1.0 != 3.0) + (2.0 == 2.0) + (4.0 > 2.0) + (3.0 <= 4.0);",
    "numeric/bits": "let x = u32(-1); console.log(x >> 31); console.log(2 | 3 ^ 8 & 1 << 3); return 0.0;",
    "numeric/casts": "let n = i32(-2); console.log(u64(n)); console.log(double(u32(n))); return 0.0;",
    "arrays/literal": "let a = [1, 2, 3]; a[1] = a[2]; return double(a[1]);",
    "numeric/compare": "if (1.0 < 2.0) { return 7.0; } return 0.0;",
    "strings/unicode": 'console.log("日本語"); return double("日本語".length());',
}
# ADR 0048: the current default is signed int. Rust inferred u64 at 2^63
# and diagnosed 2^64 at the end of the literal. Pin both sides of the change.
# Keep the Rust alias test verbatim and also run its explicitly converted form.
ALIAS_CASE = "spec/primitives/4"
CONVERTED_CASE = ALIAS_CASE + "-explicit"
INTEGER_REJECTIONS = {
    ALIAS_CASE: (
        {"accepted": True, "runtime": {"exit": 255, "stdout": "", "stderr": "", "files": {}}},
        ["$DIR/main.nx", "8", "5", "class App.run(): 型注釈 i64 と式の型 int が一致しません"]),
    "numeric/overflow": (
        {"accepted": True},
        ["$DIR/main.nx", "1", "35", "integer literal out of range for int"]),
    "numeric/overflow-magnitude": (
        {"accepted": False, "diagnostics": ["$DIR/main.nx", "1", "53", "整数リテラルが不正か u64 の範囲を超えています"]},
        ["$DIR/main.nx", "1", "33", "integer literal exceeds u64 magnitude"]),
}
IO_ERRORS = {
    "invalid-input/lexer": ("examples/compiler-mini/file/main.nx", "input.nx", b"let x = 1 - 2;"),
    "invalid-input/pcm": ("examples/io/pcm/main.nx", "audio.pcm", b"\x01"),
}
RUN = set(IO_ERRORS) | {"examples/compiler-mini/main.nx", "examples/compiler-mini/file/main.nx",
       "examples/async/main.nx", "examples/async-clock/main.nx", "examples/async-state/main.nx",
       "examples/async-events/main.nx",
       "examples/projection/main.nx", "examples/ffi/main.nx", "examples/io/fallback/main.nx", "examples/compose/main.nx",
       "threads/close", "examples/threads/main.nx", "examples/thread-ownership/main.nx", "examples/parallel/main.nx",
       "examples/reactive/main.nx", "examples/reactive-async/main.nx",
       "examples/reactive-di/main.nx", "examples/reactive-window/main.nx",
       "examples/di-scopes/main.nx", "examples/allocators/main.nx", "examples/views/main.nx", "examples/references/main.nx",
       "examples/atomic/main.nx", "examples/decimal/main.nx", "spec/primitives/6",
       "examples/object/main.nx", "examples/cqrs/main.nx", "examples/generic-factory/main.nx",
       "examples/map/main.nx", "examples/json-list/main.nx", "examples/layout/main.nx",
       "examples/generic-methods/main.nx", "spec/analysis/0", "generics/shadow",
       "examples/generics/main.nx", "patterns/order", "patterns/text", "generics/multiple", "kv/snapshot",
       "examples/destructure/main.nx", "examples/kv/main.nx",
       "examples/numeric/main.nx", "examples/arrays/main.nx", "examples/io/pcm/main.nx",
       ALIAS_CASE, CONVERTED_CASE, "numeric/bits", "numeric/casts", "numeric/overflow-u64", "arrays/literal",
       "examples/compiler-mini/self/src/main.nx", "examples/cqrs-basic/main.nx",
       "examples/enums/main.nx", "helpers/overloads", "helpers/inferred",
       "examples/bench/main.nx", "examples/struct/main.nx", "services/inferred",
       "services/overloaded", "services/record", "ownership/chain", "examples/strings/main.nx",
       "fixtures/class-parameters", "fixtures/records", "fixtures/graph", "fixtures/graph-alpha2",
       "fixtures/paths", "examples/io/main.nx",
       "fixtures/js-structs", "fixtures/js-structs-read", "fixtures/js-enums",
       "arrays/valid", "types/condition", "numeric/nan", "numeric/predicates",
       "arrays/dynamic", "numeric/divide", "numeric/double", "numeric/compare", "strings/unicode"}


def alpha_graph(old):
    """Keep a complete Rust-positive loader input at one known revision."""
    snapshot(ALPHA, old, "compiler/src", "compiler/scripts/bootstrap/fixtures/graph")
    legacy = old / "compiler/scripts/bootstrap/fixtures/graph"
    copy_graph(old / "compiler/src", legacy)
    return legacy / "main.nx"


# These two historical JS fixtures also have standalone Native programs.
# Keep their sources identical across all compilers. The original manifests
# and the JS/Native executions are checked in test-web-screens.py.
PAIRED_EXAMPLES = {"examples/js/main.nx", "examples/js-calculation/main.nx"}


def cases(tmp):
    for entry in sorted((ROOT / "examples").rglob("main.nx")):
        name = str(entry.relative_to(ROOT))
        if name in PAIRED_EXAMPLES:
            folder = (tmp / name).parent
            shutil.copytree(entry.parent, folder, ignore=shutil.ignore_patterns(".naxus", "out"))
            manifest = folder / "naxus.toml"
            manifest.write_bytes(manifest.read_bytes().replace(b'target = "js"\n', b""))
            entry = folder / entry.name
        yield name, entry
    for name, (entry, _, _) in IO_ERRORS.items():
        yield name, ROOT / entry
    yield "compiler/self", ROOT / "src/main.nx"
    for entry in sorted(ROOT.glob("scripts/bootstrap/fixtures/*/main.nx")):
        name = entry.parent.name
        folder = tmp / "fixtures" / name
        if name == "nested-routing":
            prepare_nested_routing(folder)
        elif name == "text-readers":
            prepare_text_readers(folder)
        else:
            shutil.copytree(entry.parent, folder)
        if name == "desktop-edit":
            # Supply the same ordinary project inputs as test-desktop-edit.
            for unit in ("naxus.toml", "transfer.nx"):
                shutil.copy(ROOT / "examples/text-editor" / unit, folder)
        if name == "http-response":
            for unit in ("user-controller", "create-user", "user-service"):
                shutil.copy(ROOT / f"examples/http/{unit}.nx", folder)
        if name == "records":
            for file in ("declaration.nx", "import-edge.nx"):
                shutil.copy(ROOT / "src/source" / file, folder)
        if name == "graph":
            copy_graph(ROOT / "src", folder)
            yield "fixtures/graph-alpha2", alpha_graph(tmp / "alpha2")
        if name in ("returned", "interceptor", "iostatus"):
            for file in ("syntax-error.nx", "errors.nx"):
                copy_diagnostic(ROOT / "src", file, folder)
        yield "fixtures/" + name, folder / "main.nx"
    for case, source in [
        ("argument", "class App { f(x: int): int { return x; } run() { return double(this.f(true)); } }"),
        ("recursive", "class App { f(x: double) { return this.f(x); } run() { return this.f(1.0); } }"),
        ("duplicate-signature", "class App { f(x: int): int { return x; } f(y: int): int { return y; } run() { return double(this.f(1)); } }"),
        ("moved-call", "class App { run() { let a = new List<int> {}; let b = a; a.add(2); return double(b.length()); } }"),
        ("borrowed-list", "class App { f(a: List<int>): int { let b = a; return b.length(); } run() { let xs = new List<int> {}; return double(this.f(xs)); } }"),
    ]:
        name = "diagnostics/" + case
        yield name, write(tmp, name, source)
    for case, methods, body in [
        ("overloads", "pick(n: int): int { return n + 1; } pick(n: double): double { return n + 3.0; }",
         "let a = this.pick(1); return double(a) + this.pick(4.0);"),
        ("inferred", "half(n: double) { return n / 2.0; }", "return this.half(12.0);"),
    ]:
        yield "helpers/" + case, write(tmp, "helpers/" + case, "class App { " + methods + " run() { " + body + " } }")
    # Exercise inference with overloaded methods and mixed field layout.
    for case, methods, body in [
        ("inferred", "twice(n: int) { return n * 2; }", "return double(this.s.twice(8));"),
        ("overloaded", "value(n: int) { return n + 1; } value(n: double) { return n + 2.0; }",
         "let a = this.s.value(1); return double(a) + this.s.value(3.0);"),
        ("record", "read(p: Row) { return p.x + double(p.count); }",
         'let p = new Row { count: 4, x: 1.5, active: true, label: "row" }; return this.s.read(p);'),
    ]:
        name = "services/" + case
        imports = "import { Row } from './row.nx'; " if case == "record" else ""
        entry = write(tmp, name, imports + "import { Service } from './service.nx'; "
                      "class App { constructor(private s: Service) {} run() { " + body + " } }")
        (entry.parent / "service.nx").write_text(imports + "class Service { " + methods + " }")
        if imports:
            (entry.parent / "row.nx").write_text("struct Row { x: double; active: boolean; count: int; label: string; }")
        yield name, entry
    name = "generics/shadow"
    yield name, write(tmp, name, "class App { choose<T>(x: T, y: T): T { return x; } "
                      "run() { let x = 11; let y = this.choose<int>(42, x); return double(y + x); } }")
    name = "generics/multiple"
    entry = write(tmp, name, "import { Box } from './box.nx'; class App { run() { "
                  "let x = new Box<int> { value: 2 }; let y = new Box<double> { value: 3.0 }; "
                  "return double(x.value) + y.value; } }")
    (entry.parent / "box.nx").write_text("struct Box<T> { value: T; }")
    yield name, entry
    for name, body in PROBES.items():
        yield name, write(tmp, name, "class App { run() { " + body + " } }")
    # Only literal, self-contained main files, never evaluate Rust expressions.
    pattern = r'\.write\(\s*"main\.nx",\s*r#"(.*?)"#\s*,?\s*\)'
    for spec in sorted((ROOT / "rust-compiler/crates/naxus-syntax/tests").glob("*.spec.rs")):
        for i, match in enumerate(re.finditer(pattern, spec.read_text(), re.S)):
            source = match[1]
            if '"#' in source or 'import ' in source or 'class App ' not in source:
                continue
            name = f"spec/{spec.name.split('.')[0]}/{i}"
            yield name, write(tmp, name, source)
            if name == ALIAS_CASE:
                converted = source.replace("let value: i64 = int(m);", "let value: i64 = i64(m);")
                converted = converted.replace("let i: int = value;", "let i: int = int(value);")
                yield CONVERTED_CASE, write(tmp, CONVERTED_CASE, converted)


def write(tmp, name, source):
    entry = tmp / name / "main.nx"
    entry.parent.mkdir(parents=True)
    entry.write_text(source)
    return entry


def run(args, cwd=ROOT):
    return subprocess.run(args, cwd=cwd, capture_output=True, timeout=60)


def diagnostics(data, entry):
    text = data.decode(errors="replace").replace(str(entry.parent), "$DIR")
    # Keep order, including unstructured continuation lines.
    text = re.sub(r'(?m)^([^\n]+):(\d+):(\d+) !> ', r'\1\n\2\n\3\n', text)
    return text.splitlines()


def execute(ir, name, profile):
    work = ir.parent / "work"
    work.mkdir()
    runtime = ["runtime/naxus_rt.c", "runtime/naxus_list.c"]
    if name in ("examples/map/main.nx", "examples/json-list/main.nx") or name.startswith(("maps/", "json/")):
        runtime.append("runtime/naxus_map.c")
    if name == "examples/json-list/main.nx" or name.startswith("json/"):
        runtime.append("runtime/naxus_json.c")
    if name == "examples/allocators/main.nx" or name.startswith("regions/"):
        runtime.extend(["runtime/naxus_memory.c", "runtime/naxus_map.c"])
    if name.startswith(("examples/thread", "examples/parallel/", "threads/")):
        runtime.append("runtime/naxus_threads.c")
    if name.startswith(("examples/reactive", "reactive/")):
        runtime.extend(["runtime/naxus_reactive.c", "runtime/naxus_rx_pool.c", "runtime/naxus_observers.c"])
    if name.startswith(("examples/async", "examples/reactive", "async/", "reactive/")):
        runtime.extend(["runtime/naxus_async.c", "runtime/naxus_tasks.c", "runtime/naxus_switch.S"])
    if name == "examples/kv/main.nx" or name.startswith("kv/"):
        runtime.append("runtime/naxus_kv.c")
    flags = ["-O2" if profile == "release" else "-O0"]
    if name == "examples/compiler-mini/self/src/main.nx":
        shutil.copyfile(ROOT / "examples/compiler-mini/self/input.nx", work / "input.nx")
    if name == "examples/io/fallback/main.nx":
        (work / "default.txt").write_bytes(b"fallback")
    if name == "examples/io/main.nx":
        (work / "packet.bin").write_bytes(bytes(range(256)) * 17)
    if name == "examples/io/pcm/main.nx":
        (work / "audio.pcm").write_bytes(bytes([0, 128, 1, 0, 255, 127]))
    if name == "examples/compiler-mini/file/main.nx":
        shutil.copyfile(ROOT / "examples/compiler-mini/file/input.nx", work / "input.nx")
    if name in IO_ERRORS:
        _, filename, data = IO_ERRORS[name]
        (work / filename).write_bytes(data)
    if name in IO_ERRORS or name in ("examples/compiler-mini/file/main.nx", "examples/io/pcm/main.nx",
                                     "examples/io/fallback/main.nx", "examples/io/main.nx", "examples/compiler-mini/self/src/main.nx"):
        runtime.append("scripts/io/track-io.c")
    if profile == "debug":
        if "runtime/naxus_threads.c" in runtime:
            flags.append("-DNX_TRACK_THREADS")
        instrument(ir)
        flags.extend(["-fsanitize=address", "-include", "scripts/track-alloc.h", "scripts/track-alloc.c"])
    clang = ["xcrun", "clang"] if sys.platform == "darwin" else ["clang"]
    if name == "examples/ffi/main.nx":
        # The foreign library owns strdup/free. Instrument its memory accesses,
        # and leave its allocator outside the Naxus allocation counter.
        obj = ir.with_suffix(".o")
        extra = ["-fsanitize=address"] if profile == "debug" else []
        foreign = run([*clang, flags[0], *extra, "-c", "examples/ffi/demo.c", "-o", obj])
        if foreign.returncode:
            return {"error": "link", "detail": foreign.stderr.decode(errors="replace")}
        runtime.append(obj)
    exe = ir.with_suffix("")
    link = run([*clang, "-Wno-override-module", *flags, ir, *runtime, "-o", exe])
    if link.returncode:
        return {"error": "link", "detail": link.stderr.decode(errors="replace")}
    p = run([exe], work)
    err = p.stderr
    if profile == "debug":
        if b"live=0\n" not in err or b"AddressSanitizer" in err:
            return {"error": "memory", "detail": err.decode(errors="replace")}
        err = err.replace(b"live=0\n", b"", 1)
    files = {str(f.relative_to(work)): f.read_bytes().hex() if f.is_file() else None
             for f in work.rglob("*")}
    if p.returncode < 0:
        return {"error": "signal", "detail": p.returncode}
    return {"exit": p.returncode, "stdout": p.stdout.hex(), "stderr": err.hex(), "files": files}


def compiler(profile, stages=None):
    # A distributed survey must use the producer's exact Rust executable.
    if profile == "rust" and stages and (stages / "rust/bin/naxus").is_file():
        return stages / "rust/bin/naxus"
    if profile == "stage1":
        return stages / "stage1/naxus"
    if stages and profile != "rust":
        return stages / f"{profile}-3" / "naxus"
    return ROOT / ("target/debug/naxus" if profile == "rust" else f"out/{profile}/compiler")


def measure(entry, profile, folder, stages=None):
    folder.mkdir()
    ir = folder / "program.ll"
    rust = profile == "rust"
    binary = compiler(profile, stages)
    # Rust finds the private fixture package by walking up from the
    # entry. The self-hosted compiler takes its package root explicitly.
    packages = ROOT / "packages"
    if entry.parent.parts[-2:] == ("fixtures", "text-readers"):
        packages = entry.parent / "packages"
    p = run([binary, "compile", entry, "-o" if rust else packages, ir])
    diag = diagnostics(p.stdout + p.stderr, entry)
    if p.returncode not in (0, 1) or ir.exists() != (p.returncode == 0):
        return {"error": "compiler", "exit": p.returncode, "detail": diag}
    if p.returncode:
        if not diag or any("panicked at" in line for line in diag):
            return {"error": "compiler", "exit": p.returncode, "detail": diag}
        return {"accepted": False, "diagnostics": diag}
    check = run(["llvm-as", ir, "-o", "/dev/null"])
    if check.returncode:
        return {"error": "invalid-ir", "detail": check.stderr.decode(errors="replace")}
    return {"accepted": True}


def compare(ref, actual):
    if "error" in ref:
        return "reference-error"
    if "error" in actual:
        return actual["error"]
    if ref["accepted"] != actual["accepted"]:
        return "over-reject" if ref["accepted"] else "false-accept"
    if not ref["accepted"]:
        return "reject-match" if ref == actual else "diagnostic-diff"
    if "runtime" not in ref:
        return "compile-match"
    return "run-match" if ref == actual else "runtime-diff"


# Rust follows WebServer -> WebDelivery -> LoopbackRequest before it
# checks @Available or parses the application's remaining imports.
WEB_SERVER_REJECTION = {
    "accepted": False,
    "diagnostics": [
        f"{ROOT / 'packages/@naxus/http/request-io.nx'}: !> extern 専用ファイル名は `*-self.ffi.nx` にしてください",
    ],
}

# Every entry still runs on Rust. Only these known language gaps require
# an additional reference for successful code generation (including ASan).
WORKSPACE = {
    "compiler/self": "不正な外部依存: tooling",
    "examples/compiler-mini/self/src/main.nx": "不正な外部依存: tooling",
    "examples/web/main.nx": "@Available",
    "examples/static-web/src/main.nx": WEB_SERVER_REJECTION,
    "examples/web-screens/src/main.nx": WEB_SERVER_REJECTION,
    "examples/web-pg/main.nx": "@Available",
    "examples/store-desktop/main.nx": "search-component.nx\n14\n8\n(",
    "examples/text-editor/main.nx": "extern 専用ファイル名",
    # Rust expects a class body at the first implements clause.
    "fixtures/class-parameters": "$DIR/editor.nx\n2\n14\n{",
    # The legacy parser requires ')' at the first constructor type argument.
    "fixtures/expression-scope": {
        "accepted": False,
        "diagnostics": ["$DIR/pg.nx", "10", "37", ")"],
    },
    # The Rust service parser stops at the owned initializer. Its extern
    # file convention also predates the current IO package.
    "fixtures/pg-lease": {
        "accepted": False,
        "diagnostics": [str(ROOT / "packages/@naxus/orm/pg-session.nx"), "9", "25", ";"],
    },
    "fixtures/resource-pool": {
        "accepted": False,
        "diagnostics": [str(ROOT / "packages/@naxus/io/resource-pool.nx")
                        + ": !> extern 専用ファイル名は `*-self.ffi.nx` にしてください"],
    },
    "fixtures/graph": "class SourceGraph.locatePublication(): 引数への代入はできません",
    # The Rust compiler supports scalar returns but requires MutRef for field writes.
    "fixtures/js-structs": "$DIR/main.nx\n22\n5\nclass App.change(): 書き込みには MutRef が必要です",
    # The JS probe deliberately shadows the SDK reader with a local service.
    "fixtures/http-integer": "!> クラス名が重複しています: JsonInteger",
    "fixtures/http-response": "Http.ok は未対応",
    "fixtures/outbound": {
        "accepted": False,
        "diagnostics": ["$DIR/probe.nx", "59", "31", "struct リテラルには少なくとも 1 フィールドが必要です"],
    },
    "fixtures/instance-server": "@Available",
    "fixtures/pg-migration": "List の借用",
    # PgSql imports PgData. Rust expects ';' before the field initializer (ADR 0033).
    "fixtures/pg-queries": {
        "accepted": False,
        "diagnostics": [str(ROOT / "packages/@naxus/orm/pg-data.nx"), "19", "43", ";"],
    },
    "fixtures/shared-editor": {
        "accepted": False,
        "diagnostics": ["$DIR/note-component.nx", "15", "22", ";"],
    },
    "fixtures/desktop-edit": {
        "accepted": False,
        "diagnostics": ["$DIR/note-component.nx", "10", "7", "("],
    },
    "fixtures/component-instances": "board.nx\n10\n10\n(",
    "fixtures/nested-routing": "search.nx\n9\n7\n(",
    "fixtures/public-get": {
        "accepted": False,
        "diagnostics": ["$DIR/public-reads.nx", "21", "30", "struct リテラルには少なくとも 1 フィールドが必要です"],
    },
}


JS_BUILD_LOCKS = {profile: Lock() for profile in ("stage1", *PROFILES[1:])}


def js_driver(fixtures, profile, stages, sdk):
    # Fixtures share one private driver per generation. Only serialize its
    # construction. A failed build must never publish a partial executable.
    work = fixtures / ("comparison-" + profile)
    binary = work / "probe/naxus"
    with JS_BUILD_LOCKS[profile]:
        if not binary.is_file():
            driver = runpy.run_path(str(ROOT / "scripts/bootstrap/build-comparison.py"))["driver"]
            with TemporaryDirectory(dir=fixtures) as tmp:
                staging = Path(tmp) / "build"
                driver(compiler(profile, stages), sdk, staging, release=profile != "debug")
                staging.rename(work)
    return binary


def js_fixture(entry, profile, dest, stages):
    shutil.copytree(entry.parent, dest, ignore=shutil.ignore_patterns("out", ".naxus"))
    sdk = stages / "candidate" if (stages / "candidate").is_dir() else stages / "SDK 日本"
    env = dict(os.environ, NAXUS_SDK=str(sdk))
    binary = js_driver(entry.parent.parent, profile, stages, sdk)
    subprocess.run([binary, "build"], cwd=dest, env=env, check=True, timeout=60)
    module = dest / "out/debug/main.mjs"
    subprocess.run(["node", "--check", module], check=True, timeout=30)
    return {"accepted": True, "js": sha256(module.read_bytes()).hexdigest()}


def survey(name, entry, folder, stages=None, *, prepare=False, prepared=None):
    results = {}
    ref = "stage1" if stages and name in WORKSPACE else "rust"
    js = ref == "stage1" and name.startswith("fixtures/") and example_target(entry, entry.parent) == "js"
    profiles = ("rust", "stage1", *PROFILES[1:]) if ref == "stage1" else PROFILES
    # The JS comparison driver needs the packaged SDK. Its check stays
    # entirely in the second phase. All other references need only stage 1.
    first = () if js else profiles[:-2]
    if prepare:
        profiles = first
    if prepared is not None:
        if set(prepared) != set(first):
            raise ValueError(f"incomplete references: {name}")
        results.update(prepared)
        profiles = profiles[len(first):]
    for profile in profiles:
        dest = folder / profile
        try:
            if js and profile != "rust":
                result = js_fixture(entry, profile, dest, stages)
            else:
                result = measure(entry, profile, dest, stages)
            if name in RUN and result.get("accepted") and (
                    profile in ("rust", ref) or results[ref].get("accepted")):
                runtime = execute(dest / "program.ll", name, profile)
                if "error" in runtime:
                    result.update(runtime)
                else:
                    result["runtime"] = runtime
        except subprocess.TimeoutExpired:
            result = {"error": "timeout"}
        results[profile] = result
    if prepare:
        return results
    status = {p: compare(results[ref], results[p]) for p in PROFILES[1:]}
    if name in INTEGER_REJECTIONS:
        legacy, diagnostic = INTEGER_REJECTIONS[name]
        expected = {"accepted": False, "diagnostics": diagnostic}
        checked = {p: compare(expected, results[p]) if results["rust"] == legacy else "reference-error"
                   for p in PROFILES[1:]}
        return {"results": results, "reference": "ADR 0048", "expected": expected,
                "rust_status": status, "status": checked}
    if ref == "stage1":
        rust = results["rust"]
        expected = WORKSPACE[name]
        if isinstance(expected, str):
            matches = expected in "\n".join(rust.get("diagnostics", []))
        else:
            matches = rust == expected
        if not matches:
            raise AssertionError((name, "unexpected Rust result", rust))
        for profile in PROFILES[1:]:
            if results[profile].get("js") != results[ref].get("js"):
                status[profile] = "js-diff"
    return {"results": results, "reference": ref, "status": status}


# These applications need network or database fixtures to run. The isolated
# integration suite exercises them separately from the portable survey.
SERVICES = {f"examples/{app}/main.nx" for app in (
    "http", "routing", "interceptors", "web", "web-pg", "pg", "pg-http",
    "cqrs-strict", "cqrs-strict/export", "cqrs-strict/http",
)}


def regression(name, status):
    if name in INTEGER_REJECTIONS:
        return status != "reject-match"
    if name in PAIRED_EXAMPLES or name in SERVICES or (name in WORKSPACE and name not in RUN):
        return status != "compile-match"
    if name in RUN:
        return status != "run-match"
    if name.startswith("diagnostics/") or name == "examples/di-scopes/invalid/main.nx":
        return status != "reject-match"
    if name in ("arrays/negative", "arrays/constant", "arrays/length", "arrays/bounds",
                "types/annotation", "types/duplicate", "types/no-return", "ownership/move",
                "ownership/second", "spec/primitives/0", "spec/errors/6", "spec/errors/7",
                "spec/errors/8", "spec/errors/9"):
        return status != "reject-match"
    if name.startswith("fixtures/") or name in ("compiler/self", "examples/main.nx"):
        return status != "compile-match"
    return False


def survey_cases(entries, stages, jobs, *, prepare=False, references=None):
    # Each case owns its output. Keep all profiles of one case together:
    # executing a program depends on what its reference compiler accepted.
    def check(pair):
        name, entry = pair
        with TemporaryDirectory() as out:
            folder = Path(out).resolve()
            if prepare:
                return name, survey(name, entry, folder, stages, prepare=True)
            if references is not None:
                return name, survey(name, entry, folder, stages, prepared=references[name])
            return name, survey(name, entry, folder, stages)

    if jobs == 1:
        return dict(map(check, entries))
    with ThreadPoolExecutor(max_workers=jobs) as workers:
        return dict(workers.map(check, entries))


def reference_inputs(entries, stages):
    return {
        "stages": stages.name,  # Per-run random ID survives relocation to the SDK job.
        "binaries": {p: sha256(compiler(p, stages).read_bytes()).hexdigest() for p in ("rust", "stage1")},
        "entries": {name: sha256(entry.read_bytes()).hexdigest() for name, entry in entries},
    }


def read_references(path, digest, entries, stages):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("reference report failed verification")
    prepared = json.loads(raw)
    references = prepared["references"]
    if (prepared["inputs"] != reference_inputs(entries, stages)
            or not isinstance(references, dict)
            or list(references) != [name for name, _ in entries]
            or not all(isinstance(row, dict) for row in references.values())):
        raise ValueError("reference inputs or cases changed")
    return references


def main():
    parser = argparse.ArgumentParser()
    phase = parser.add_mutually_exclusive_group()
    phase.add_argument("--prepare-references", action="store_true")
    phase.add_argument("--references", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("--filter", default="")
    parser.add_argument("--jobs", type=int, default=1, help="independent cases in parallel")
    parser.add_argument("--stages", type=Path, help="use the verified Stage 3 compilers from check-bootstrap-stages")
    parser.add_argument("--compare-cases", type=Path, help="require the same case results as an earlier report")
    parser.add_argument("--strict", action="store_true", help="fail on all differences")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    if args.report.exists():
        parser.error("use a fresh report path")
    if args.prepare_references or args.references:
        if not args.stages or args.filter or args.strict or args.compare_cases:
            parser.error("split execution requires the full staged survey")
    if args.stages:
        args.stages = args.stages.resolve()
    if args.prepare_references:
        with TemporaryDirectory() as d:
            entries = list(cases(Path(d).resolve()))
            inputs = reference_inputs(entries, args.stages)
            rows = survey_cases(entries, args.stages, args.jobs, prepare=True)
            if len(rows) != len(entries) or not rows:
                parser.error("missing or repeated reference cases")
            with args.report.open("x", encoding="utf-8") as output:
                json.dump({"inputs": inputs, "references": rows}, output)
            print(f"Prepared references for {sum(bool(row) for row in rows.values())} cases")
            return 0
    if args.stages:
        evidence = json.loads((args.stages / "report.json").read_text())
        if sha256(compiler("stage1", args.stages).read_bytes()).hexdigest() != evidence["stage1"]:
            parser.error("Stage 1 executable failed verification")
        for profile in PROFILES[1:]:
            actual = sha256(compiler(profile, args.stages).read_bytes()).hexdigest()
            for stage in (2, 3):
                if actual != evidence["products"][f"{profile}-{stage}"]["naxus"]:
                    parser.error(f"{profile} Stage 3 executable failed verification")
    with TemporaryDirectory() as d:
        entries = ((name, entry) for name, entry in cases(Path(d).resolve()) if args.filter in name)
        references = None
        if args.references:
            entries = list(entries)
            references = read_references(args.references, evidence["references"], entries, args.stages)
        rows = survey_cases(entries, args.stages, args.jobs, references=references)
    for name in (*INTEGER_REJECTIONS, "numeric/overflow-u64", CONVERTED_CASE):
        if args.filter in name and name not in rows:
            parser.error(f"missing integer probe: {name}")
    if not rows:
        parser.error("no matching cases")
    counts = {p: Counter(row["status"][p] for row in rows.values()) for p in PROFILES[1:]}
    groups = {}
    regressions = []
    for name, row in rows.items():
        if "rust_status" in row:
            print(name, "vs Rust:", row["rust_status"], "vs ADR 0048:", row["status"])
        parts = name.split("/")
        feature = parts[1] if parts[0] in ("examples", "spec", "fixtures") else parts[0]
        group = groups.setdefault(feature, {p: Counter() for p in PROFILES[1:]})
        for profile, status in row["status"].items():
            group[profile][status] += 1
            if regression(name, status):
                regressions.append([name, profile, status])
    report = {"revision": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
              "dirty": bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT)),
              "binaries": {p: sha256(compiler(p, args.stages).read_bytes()).hexdigest() for p in PROFILES},
              "counts": counts, "features": groups, "regressions": regressions, "cases": rows}
    if args.stages:
        report["binaries"]["stage1"] = evidence["stage1"]
        print("References:", Counter(row["reference"] for row in rows.values()))
    with args.report.open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write("\n")
    print(len(rows), counts)
    # Compare split and serial surveys even after the temporary report expires.
    print("Case results SHA-256:", sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest())
    if args.compare_cases:
        previous = json.loads(args.compare_cases.read_text())["cases"]
        changed = sorted(k for k in rows.keys() | previous.keys() if previous.get(k) != rows.get(k))
        if changed:
            print("case results changed:", changed)
            return 1
        print("all case results matched the supplied report")
    allowed = {"run-match", "compile-match", "reject-match"}
    if not args.strict:
        allowed.update(("diagnostic-diff", "over-reject"))
    if regressions:
        print("Regressions:", regressions)
    if args.strict and any(row["reference"] != "rust" for row in rows.values()):
        return 1
    return int(bool(regressions) or any(set(c) - allowed for c in counts.values()))


if __name__ == "__main__":
    sys.exit(main())
