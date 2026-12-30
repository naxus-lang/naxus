"""Build the development SDK's independent, read-only text members."""
from pathlib import Path
import re
import shutil
import subprocess
import sys

from list_member import bridge, lowering
from prefix_member import development_prefix

VIEWS = {
    "naxus_string_bytes": ("wp", "length"),
    "naxus_string_eq": ("dpp", "equal"),
}


def read_only(sdk, work, compiler, standard, *, selected=("naxus_string_bytes",)):
    work.mkdir()
    packages = work / "packages"
    source = packages / "@naxus/text"
    source.mkdir(parents=True)
    for name in ("text-buffer.nx", "string-view.nx"):
        shutil.copy2(standard / "text/storage" / name, source)
    shutil.copy2(standard / "text/naxus.toml", source)
    memory = standard / "list"
    shutil.copy2(memory / "memory-ffi.nx", source)
    entry = work / "main.nx"
    entry.write_text("import { StringView } from '@naxus/text/string-view';\n"
                     "class App { constructor(private view: StringView) {} run() {\n"
                     "this.view.length(u64(0)); this.view.equal(u64(0), u64(0));\n"
                     "return 0.0; } }\n")
    checked = work / "checked.ll"
    subprocess.run([compiler, "compile", entry, packages, checked], cwd=work, check=True)
    ir = checked.read_text()
    assert ir.count("define i32 @main(") == 1
    # The generic header can contain an unreferenced nx.text.replace and
    # its declarations. Neither operation under test may call any of them.
    assert set(re.findall(r"@naxus_string_\w+", ir)) <= {"@naxus_string_dup", "@naxus_string_free"}
    assert ir.count("@nx.text.replace(") == ir.count("define internal void @nx.text.replace(")
    # Keep the checked call graph closed. These accessors only inspect words,
    # and equality may use the type-independent byte range comparison.
    methods = re.findall(r"define internal \w+ @StringView\.(\w+)\$[^()]+\((.*?)(?=define |$)", ir, re.S)
    assert sorted(name for name, _ in methods) == ["data", "equal", "length"]
    for name, body in methods:
        allowed = {"llvm.trap", "nx_load_word_at"}
        if name == "equal":
            allowed = {"llvm.trap", "nx_equal_bytes", "StringView.data$.u64", "StringView.length$.u64"}
        calls = re.findall(r"call [^ ]+ @([^ (]+)\(", body)
        assert body.count("call ") == len(calls) and "invoke " not in body
        assert set(calls) <= allowed, (name, calls)
    raw = work / "raw.ll"
    sysroot = subprocess.check_output(["xcrun", "--show-sdk-path"], text=True).strip()
    subprocess.run(["clang", "-isysroot", sysroot, "-I", sdk / "runtime", "-O0", "-mcpu=generic",
                    "-Xclang", "-disable-O0-optnone", "-emit-llvm", "-S", memory / "raw-memory.c",
                    "-o", raw], check=True)
    target = [line for line in raw.read_text().splitlines() if line.startswith("target ")]
    assert len(target) == 2 and "target datalayout" not in ir and "target triple" not in ir
    wrappers = [bridge(name, signature, method, len(signature) - 1, owner="StringView")
                for name, (signature, method) in VIEWS.items()]
    module = work / "views.ll"
    module.write_text("\n".join([*target, ir, *wrappers]))
    linked = work / "views.bc"
    subprocess.run(["llvm-link", raw, module, "-o", linked], check=True)
    for name in selected:
        result = work / (name + ".ll")
        subprocess.run(["opt", *lowering([name]), "-S", linked, "-o", result], check=True)
        code = result.read_text()
        assert code.count("define ") == 1 and code.count("@naxus_") == 1
        assert re.search(r"^define [^@]*@" + name + r"\(", code, re.M)
        assert not re.search(r"\b(invoke|store|atomicrmw|cmpxchg)\b", code)
        allowed = {"memcmp", "bcmp"} if name == "naxus_string_eq" else set()
        assert set(re.findall(r"@([^ (]+)\(", code)) <= {name} | allowed
        assert "call " not in code or bool(allowed)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    from search_member import search_members

    sdk, work, compiler, standard = (Path(arg).resolve() for arg in sys.argv[1:])
    read_only(sdk, work, compiler, standard)
    development_prefix(compiler, work, standard)
    search_members(compiler, work, standard)
