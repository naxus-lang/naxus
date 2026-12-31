"""Link one optional core archive member from checked Naxus and its private ABI."""
from pathlib import Path
import re
import shutil
import subprocess
import sys

from list_member import lowering

PUBLIC = {"nx_resource_" + op for op in (
    "pool", "reserve", "ticket", "claim", "take", "store", "accept", "end_use", "release", "close")}


def storage(work, compiler, source):
    unit, packages = work / "resource", work / "resource-packages"
    unit.mkdir()
    packages.mkdir()
    for path in source.glob("*.nx"):
        shutil.copy2(path, unit)
    adapter = source / "adapter.c"
    bindings = re.findall(r'^BIND\((Word|int32_t), (\w+), (Word(?:, Word)*)\);',
                          adapter.read_text(), re.M)
    assert len(bindings) == len(PUBLIC)
    calls, aliases = [], []
    for result, method, inputs in bindings:
        count = len(inputs.split(","))
        args = ", ".join(["i64(0)"] * count)
        calls.append(f"this.storage.{method}({args});")
        sig = ", ".join(["ptr", *(["i64"] * count), "ptr"])
        ty = "i64" if result == "Word" else "i32"
        symbol = f"ResourceStore.{method}$" + ".i64" * count
        aliases.append(f"@impl_{method} = alias {ty} ({sig}), ptr @{symbol}")
    main = unit / "main.nx"
    main.write_text("import { ResourceStore } from './resource-store.nx';\n"
                    "class App { constructor(private storage: ResourceStore) {} run() {\n"
                    + "\n".join(calls) + "\nreturn 0.0; } }\n")
    module, abi = unit / "module.ll", unit / "abi.ll"
    linked, output = unit / "linked.bc", work / "resource.ll"
    subprocess.run([compiler, "compile", main, packages, module], cwd=unit, check=True)
    ir = module.read_text()
    for alias in aliases:
        symbol = alias.split("ptr @")[1]
        assert re.search(r"define internal (i32|i64) @" + re.escape(symbol) + r"\(", ir), symbol
    sysroot = subprocess.check_output(["xcrun", "--show-sdk-path"], text=True).strip()
    subprocess.run(["clang", "-isysroot", sysroot, "-O0", "-mcpu=generic", "-Xclang",
                    "-disable-O0-optnone", "-emit-llvm", "-S", adapter, "-o", abi], check=True)
    layout = [s for s in abi.read_text().splitlines() if s.startswith("target ")]
    module.write_text("\n".join([*layout, ir, *aliases, ""]))
    subprocess.run(["llvm-link", abi, module, "-o", linked], check=True)
    subprocess.run(["opt", *lowering(PUBLIC), linked, "-S", "-o", output], check=True)
    ir = output.read_text()
    assert "@main(" not in ir and "@naxus_" not in ir and "@PQ" not in ir
    assert set(re.findall(r"define [^@]*@(nx_resource_\w+)\(", ir)) == PUBLIC
    assert "@impl_" not in ir
    return output


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    storage(*(Path(p).resolve() for p in sys.argv[1:]))
