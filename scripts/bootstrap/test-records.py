"""Exercise actual loader records, including partial copy and list growth failure."""
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from instrument import instrument
from fixtures_support import copy_graph

ROOT = Path(__file__).resolve().parents[2]
LOAD = ROOT / "naxus-compiler/src/source"
CLANG = ["xcrun", "clang"] if sys.platform == "darwin" else ["clang"]


def exercise(binary, expected, fail=None):
    env = os.environ.copy()
    env.pop("NX_FAIL_AT", None)
    if fail:
        env["NX_FAIL_AT"] = str(fail)
    p = subprocess.run([binary], text=True, capture_output=True, env=env, timeout=10)
    if fail:
        assert p.returncode == 1 and "OutOfMemoryError" in p.stderr, (fail, p)
    else:
        assert (p.returncode, p.stdout) == expected, p
    return p.stderr


def check(folder, fixture, expected):
    folder.mkdir()
    entry = folder / "main.nx"
    shutil.copy(Path(__file__).parent / "fixtures" / fixture / "main.nx", entry)
    for name in ("declaration.nx", "import-edge.nx"):
        shutil.copy(LOAD / name, folder)
    if fixture == "graph":
        copy_graph(LOAD.parent, folder)
    for profile in ("rust", "debug", "release"):
        ir = folder / (profile + ".ll")
        compiler = ROOT / "naxus-compiler/out" / profile / "naxus"
        command = ([ROOT / "target/debug/naxus", "compile", entry, "-o", ir] if profile == "rust"
                   else [compiler, "compile", entry, ROOT / "packages", ir])
        subprocess.run(command, check=True, timeout=30)
        subprocess.run(["llvm-as", ir, "-o", "/dev/null"], check=True)
        if fixture == "temporaries" and profile != "rust":
            code = ir.read_text()
            assert code.count("define internal void @nx.text.replace(ptr %slot, ptr %new) noinline") == 1
            assert "call void @nx.text.replace(ptr %saved" in code
            assert "call void @nx.text.replace(ptr %v" in code
            assert code.count("define internal void @nx.temps.release(") == 1
            assert code.count("%temporaries = alloca") == 2
            assert code.count("call void @nx.temps.release(") >= 3
        if fixture == "records" and profile != "rust":
            code = ir.read_text()
            for row in ("Declaration", "ImportEdge"):
                assert code.count(f"define internal void @drop.{row}(ptr %row) noinline") == 1
        flags = ["-O2" if profile == "release" else "-O0"]
        if profile == "debug":
            instrument(ir)
            flags.extend(["-fsanitize=address", "-DNX_ALLOC_PROFILE", "-include",
                          "scripts/track-alloc.h", "scripts/track-alloc.c"])
        exe = folder / profile
        subprocess.run([*CLANG, "-Wno-override-module", *flags, ir, "runtime/naxus_rt.c",
                        "runtime/naxus_list.c", "-o", exe], check=True)
        stderr = exercise(exe, expected)
        if profile == "debug":
            assert stderr.endswith("remaining=0 live=0\n"), stderr
            allocations = int(re.search(r"allocations=(\d+)", stderr)[1])
            assert allocations >= (22 * 2 + 3 if fixture == "records" else 15)
            for fail in range(1, allocations + 1):
                result = exercise(exe, expected, fail)
                assert result.endswith("remaining=0 live=0\n"), (fail, result)
            print(f"{fixture}: {allocations} allocation failures rolled back without leaks")
        else:
            assert not stderr, stderr


    if fixture == "graph":
        good = entry.read_text()
        for invalid in (good.replace('begin("./main.nx", "main.nx", "class App {}")', 'begin("main.nx")'),
                        good.replace('graph.finish(second)', 'graph.finish("second")'),
                        good.replace('graph.path(graph.find("語.nx"))', 'graph.path(0, 1)')):
            assert invalid != good
            entry.write_text(invalid)
            for profile in ("rust", "debug", "release"):
                command = ([ROOT / "target/debug/naxus", "check", entry] if profile == "rust" else
                           [ROOT / "naxus-compiler/out" / profile / "naxus", "check", entry, ROOT / "packages"])
                p = subprocess.run(command, capture_output=True, timeout=30)
                assert p.returncode == 1, p


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        if sys.platform == "darwin":
            for unit in ("text-scratch", "text-batch"):
                exe = Path(tmp) / unit
                subprocess.run([*CLANG, "-O1", "-fsanitize=address,undefined",
                                "-fno-sanitize-recover=all", Path(__file__).with_name(f"test-{unit}.c"),
                                "-o", exe], check=True)
                subprocess.run([exe], check=True, timeout=15)
        check(Path(tmp) / "temporaries", "temporaries", (42, ""))
        check(Path(tmp) / "records", "records", (42, "最初\n./日本語.nx\n最後\n"))
        check(Path(tmp) / "graph", "graph", (13, "語.nx\nclass App {}\nValue\nValue\n"))
