"""Build a single private map.o from the checked storage and the ABI binding."""
from pathlib import Path
import re
import shutil
import subprocess
import sys

from list_member import lowering

ROOT = Path(__file__).resolve().parents[2]
PUBLIC = {"naxus_map_" + name for name in (
    "new", "new_with_drop", "in", "free", "clone", "size", "has", "get_int",
    "set_string", "get_string", "take_string", "set_ptr", "get_ptr", "take_ptr",
    "set_point", "get_point_into",
)}
PUBLIC.update(f"naxus_map_{op}_{ty}" for op in ("set", "try_get", "take")
              for ty in ("int", "bool", "f64"))


def check_calls(ir, source, roots):
    allowed = set(re.findall(r'function (\w+)\(', (source / "storage-ffi.nx").read_text()))
    graph = {}
    for part in ir.split("define internal ")[1:]:
        body = part.split("define ")[0]
        name = body.split("@", 1)[1].split("(")[0]
        if name.startswith("MapStore."):
            graph[name] = re.findall(r'call [^ ]+ @([^ (]+)\(', body)
            assert body.count("call ") == len(graph[name]) and "invoke " not in body

    visited = set()

    def visit(name, stack):
        if name in allowed or name == "llvm.trap" or name in visited:
            return
        assert name in graph and name not in stack, (name, stack)
        for child in graph[name]:
            visit(child, stack + [name])
        visited.add(name)

    for name in roots:
        visit(name, [])
    assert visited == set(graph)


def compile_storage(source, compiler, work):
    # Only the compiler knows the storage layout. Select the same methods
    # as the independent Native module test without needing a finished CLI.
    packages = work / "packages"
    packages.mkdir()
    unit = work / "unit"
    unit.mkdir()
    for name in ("map-head", "map-cell", "map-store", "storage-ffi"):
        shutil.copy2(source / f"{name}.nx", unit)
    bindings = re.findall(r'^BIND\((Word|int32_t), (\w+), "([^"]+)",',
                          (source / "adapter.c").read_text(), re.M)
    assert len(bindings) == 8
    calls, aliases = [], []
    for result, method, suffix in bindings:
        types = suffix.split(".")[1:]
        args = ", ".join(t + "(0)" for t in types)
        calls.append(f"this.storage.{method}({args});")
        params = ["ptr", *({"int": "i32", "i64": "i64"}[t] for t in types), "ptr"]
        ty = "i64" if result == "Word" else "i32"
        aliases.append(f"@impl_{method} = alias {ty} ({', '.join(params)}), ptr @MapStore.{method}$" + suffix)
    main = unit / "main.nx"
    main.write_text("import { MapStore } from './map-store.nx';\n"
                    "class App { constructor(private storage: MapStore) {} run() {\n"
                    + "\n".join(calls) + "\nreturn 0.0; } }\n")
    module = work / "checked.ll"
    subprocess.run([compiler, "compile", main, packages, module], cwd=work, check=True)
    ir = module.read_text()
    assert "@naxus_map_" not in ir and "@naxus_list_" not in ir
    assert ir.count("define i32 @main(") == 1
    assert "target datalayout" not in ir and "target triple" not in ir
    check_calls(ir, source, (a.split("ptr @")[1] for a in aliases))
    for alias in aliases:
        name = alias.split("ptr @")[1]
        assert re.search(r"define internal (i32|i64) @" + re.escape(name) + r"\(", ir), name
    return ir + "\n" + "\n".join(aliases) + "\n"


def map_lowering(public, limit):
    flags = [flag for flag in lowering(public) if not flag.startswith("-inline-threshold=")]
    flags.append(f"-inline-threshold={limit}")
    # The aliases become direct calls after globalopt. Expose the constant
    # type tags and empty error slots to the inliner at this point too.
    flags[0] += (",cgscc(function-attrs,inline),function(sroa,early-cse,lower-constant-intrinsics,"
                 "instcombine,jump-threading,simplifycfg,gvn,dse,instcombine,simplifycfg),globaldce,verify")
    return flags


def lower_member(linked, output):
    # Keep the direct integer read free of call overhead. Inlining the
    # probe into every typed ABI entry duplicates it throughout Debug
    # executables. Optimize disjoint exports, then emit one archive member.
    direct = {"naxus_map_get_int"}
    parts = []
    for name, exports, limit in (("direct", direct, 1200), ("shared", PUBLIC - direct, 180)):
        flags = map_lowering(exports, limit)
        part = output.with_suffix(f".{name}.bc")
        subprocess.run(["opt", *flags, linked, "-o", part], check=True)
        parts.append(part)
    combined = output.with_suffix(".combined.bc")
    subprocess.run(["llvm-link", *parts, "-o", combined], check=True)
    # Propagate the zero failure flag through shared calls. Reject any
    # residual state, including copies renamed when linking the parts.
    fold = ("ipsccp,globalopt,deadargelim,function(sroa,instcombine,simplifycfg,dse),"
            "globaldce,globalopt,function(instcombine,simplifycfg),globaldce,verify")
    subprocess.run(["opt", "-passes=" + fold, "-S", combined, "-o", output], check=True)


def storage(sdk, work, compiler=None, standard=ROOT / "standard", tracked=False):
    source = standard / "map"
    work.mkdir()
    ir = compile_storage(source, compiler or sdk / "bin/naxus-compiler", work)
    abi, module = work / "abi.ll", work / "module.ll"
    linked, output = work / "linked.bc", work / "map.ll"
    flags = ["-include", ROOT / "scripts/track-alloc.h"] if tracked else []
    sysroot = subprocess.check_output(["xcrun", "--show-sdk-path"], text=True).strip()
    subprocess.run(["clang", "-isysroot", sysroot, "-I", sdk / "runtime", *flags, "-O0",
                    "-mcpu=generic", "-Xclang", "-disable-O0-optnone", "-emit-llvm", "-S",
                    source / "adapter.c", "-o", abi], check=True)
    layout = [s for s in abi.read_text().splitlines() if s.startswith("target ")]
    assert len(layout) == 2
    module.write_text("\n".join([*layout, ir]))
    subprocess.run(["llvm-link", abi, module, "-o", linked], check=True)
    # Inline primitive reads and writes before selecting the final -O0/-O2.
    # Use the same module boundary and verifier as the other standard types.
    lower_member(linked, output)
    ir = output.read_text()
    if "@initial_state" in ir or re.search(r"^@\S+ = .*\bglobal\b", ir, re.M):
        raise RuntimeError("Map storage must not retain global state")
    assert "@main(" not in ir and not re.search(r"\bcall\b[^\n]*@naxus_(map|list)_", ir)
    assert set(re.findall(r"define [^@]*@(naxus_map_\w+)\(", ir)) == PUBLIC
    imports = set(re.findall(r"declare [^@]+@([^ (]+)\(", ir))
    allowed = {"malloc", "calloc", "free", "memcmp", "bcmp", "__memset_chk",
               "tracked_malloc", "tracked_calloc", "tracked_free"}
    assert all(s.startswith("llvm.") or s in allowed for s in imports), imports
    assert not re.search(r"\bcall\b[^\n]*@nx_raw_", ir)
    # Reintroducing an out-of-line match or its error slot regresses
    # lookup even when no failure path is reachable.
    lookup = ir.split("@naxus_map_get_int(", 1)[1].split("\n}", 1)[0]
    assert "alloca " not in lookup and not re.search(r'\bcall\b[^\n]*(MapStore\.|impl_)', lookup)
    return output


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    sdk, work, compiler, standard = map(Path, sys.argv[1:])
    storage(sdk.resolve(), work.resolve() / "map", compiler.resolve(), standard.resolve())
