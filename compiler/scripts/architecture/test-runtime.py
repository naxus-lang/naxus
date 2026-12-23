"""Compare Rust and split AOT link inputs without requiring OpenSSL or a PostgreSQL server."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import split_build


def split(parts):
    def pg_config(args, text):
        assert args[0] == "pg_config" and text
        return {"--includedir": "/pg/include", "--libdir": "/pg/lib"}[args[1]]

    with patch.dict(os.environ, OPENSSL_DIR="/openssl"), patch.object(subprocess, "check_output", pg_config):
        return [v.relative_to(ROOT).as_posix() if isinstance(v, Path) else v
                for v in split_build.runtime_links(parts)]


def check(probe, work, names, ops=()):
    decls = "".join(f"declare void @{name}()\n" for name in names.split())
    calls = "".join(f"  call i64 @nx_async_cmd(ptr %ctx, i32 {op}, i64 0)\n" for op in ops)
    rust = subprocess.check_output([probe], input=decls + calls, text=True).splitlines()
    for texts in ((decls + calls,), (decls, calls)):
        parts = []
        for i, text in enumerate(texts):
            path = work / f"unit{i}.ll"
            path.write_text(text)
            parts.append(path)
        actual = split(parts)
        if rust != actual:
            raise AssertionError((names, ops, rust, actual))
    return rust


def check_examples(probe, work):
    compiler = ROOT / "target/debug/naxus"
    count = 0
    for source in sorted((ROOT / "examples").rglob("main.nx")):
        if source == ROOT / "examples/di-scopes/invalid/main.nx":
            continue
        if source == ROOT / "examples/browser/main.nx":
            # The DOM entry is JS-only. Run both native link plans against the
            # same portable search implementation exercised by test-browser.py.
            (work / "search.nx").write_bytes(source.with_name("search.nx").read_bytes())
            source = work / "main.nx"
            source.write_text('import { Search } from "./search.nx";\n'
                              'class App { constructor(private search: Search) {} '
                              'run() { console.log(this.search.sum("京")); return 0.0; } }')
        if source.parent in (ROOT / "examples/js", ROOT / "examples/js-calculation"):
            # Native console output requires os, heap and runtime. Change only run's
            # dependency contract in the temporary native fixture.
            text = source.read_text()
            contract = text.rindex("@Requires(")
            source = work / "main.nx"
            body = text.index(")", contract) + 1
            source.write_text(text[:contract] + '@Requires("os", "heap", "runtime")' + text[body:])
        module = work / "combined.ll"
        units = work / f"units-{count}"
        for flags in (["-o", module], ["--emit-units", "4", "-o", units]):
            subprocess.run([compiler, "compile", source, *flags], check=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE, text=True, timeout=60)
        parts = sorted(units.glob("unit*.ll"))
        assert len(parts) == 4
        combined = subprocess.check_output([probe], input=module.read_text(), text=True).splitlines()
        actual = split(parts)
        if combined != actual:
            raise AssertionError((source, combined, actual))
        count += 1
    assert count
    print(f"{count} examples: native and four-unit AOT runtime links match")


def main():
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        probe = work / "plan"
        subprocess.run(["rustc", "--edition=2024", ROOT / "scripts/architecture/runtime.rs",
                        "-o", probe], check=True)
        for names in ("", "naxus_json_decode naxus_print_int naxus_string_length",
                      "naxus_http_send nx_io_read", "naxus_arena_alloc naxus_threads_start",
                      "nx_path_canonical", "nx_process_arg", "nx_bootstrap_emit nx_bootstrap_link", "nx_rx_step nx_rx_reset", "nx_rx_new", "nx_web_serve nx_web_tls",
                      "nx_web_serve nx_ws_bytes nx_sse_send", "nx_web_serve nxpq_start",
                      "naxus_list_get naxus_map_get naxus_kv_set", "nx_async_net nx_async_tls"):
            check(probe, work, names)
        assert check(probe, work, "PQconnectdb") == ["-I/pg/include", "-L/pg/lib", "-lpq"]
        cmd = "nx_async_cmd"
        conservative = check(probe, work, cmd)
        for op in (999, "%opcode"):
            assert check(probe, work, cmd, [1, op]) == conservative
        for ops in ([1], [4], [5], [34, 35], [99]):
            check(probe, work, cmd, ops)
        assert "-DNX_ASYNC_FILES=0" in check(probe, work, cmd, [1])
        assert "-DNX_NO_REACTIVE" not in check(probe, work, cmd, [34])
        check_examples(probe, work)
    print("Runtime link inputs match for combined and split declarations and calls")


if __name__ == "__main__":
    main()
