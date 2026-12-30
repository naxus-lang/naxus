"""Build a private List archive member from checked Naxus, never from the old List."""
from pathlib import Path
from runpy import run_path
import os
import re
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "standard/list"
CC = "/usr/bin/clang"

# C ABI only. The first character is the result. Trailing arguments not
# present on the Naxus side are reserved layout or clone callback slots.
TYPES = dict(p="ptr", w="i64", b="i8", d="double", i="i32", v="void")


def exports():
    for kind, unit, value in (("int", "word", "w"), ("bool", "byte", "b"),
                              ("f64", "word", "d"), ("string", "word", "p")):
        prefix = "naxus_list_" + kind + "_"
        method = "string" if kind == "string" else unit
        yield prefix + "new", "p", "scalarNew", 0
        yield prefix + "in", "ppwww", unit + "In", 2
        yield prefix + "len", "wp", "length", 1
        yield prefix + "reserve", "ipw", unit + "Reserve", 2
        yield prefix + "push", "ip" + value, method + "Push", 2
        yield prefix + "set", "ipw" + value, method + "Set", 3
        yield prefix + "remove", "ip" + value, dict(int="int", f64="float").get(kind, method) + "Remove", 2
        yield prefix + "clone", "ppp", method + "Clone", 1
        yield prefix + "free", "vp", "stringFree" if kind == "string" else "scalarFree", 1
    for name, signature, method in (
        ("bool_get", "ipwp", "byteGet"), ("bool_pop", "ipp", "bytePop"),
        ("f64_get", "ipwp", "floatGet"), ("f64_pop", "ipp", "wordPop"),
        ("int_get", "wpw", "wordGet"), ("int_pop", "ipp", "wordPop"),
        ("string_get_cstr", "ppw", "stringGet"), ("string_push_cstr", "ipp", "stringPushCstr"),
        ("string_pop", "pp", "stringPop"), ("boxed_reserve", "ipw", "wordReserve"),
        ("ptr_new", "p", "ptrNew"), ("ptr_in", "ppwww", "ptrIn"),
        ("ptr_len", "wp", "length"), ("ptr_get", "ppw", "ptrGet"),
        ("ptr_push", "ipp", "ptrPush"), ("ptr_try_push", "ipp", "ptrPush"),
        ("value_push", "ippww", "valuePush"), ("ptr_reserve", "ipwww", "ptrReserve"),
        ("ptr_pop", "pp", "ptrPop"), ("ptr_take_at", "ppw", "ptrTakeAt"),
        ("ptr_replace", "ppwp", "ptrReplace"), ("ptr_free", "vpp", "ptrFree"),
        ("ptr_clone", "ppp", "ptrClone"),
    ):
        yield "naxus_list_" + name, signature, method, len(signature) - 1


def bridge(name, signature, method, count, owner="ListStorage"):
    result = TYPES[signature[0]]
    params = [TYPES[t] for t in signature[1:]]
    fields = ", ".join(f"{ty} %a{i}" for i, ty in enumerate(params))
    lines = [f"define {result} @{name}({fields}) {{",
             "%error = alloca { i1, ptr, i64, i32, i1 }", "store i1 false, ptr %error"]
    args = ["ptr null"]
    for i, ty in enumerate(params[:count]):
        value = f"%a{i}"
        if ty != "i64":
            cast = {"ptr": "ptrtoint", "i8": "zext", "double": "bitcast"}[ty]
            lines.append(f"%v{i} = {cast} {ty} {value} to i64")
            value = f"%v{i}"
        args.append("i64 " + value)
    args.append("ptr %error")
    symbol = owner + "." + method + "$" + ".u64" * count
    native = "i64" if result == "ptr" else result
    assign = "" if result == "void" else "%r = "
    lines.append(f"{assign}call {native} @{symbol}({', '.join(args)})")
    lines.extend(["%failed = load i1, ptr %error", "br i1 %failed, label %fail, label %ok",
                  "fail: call void @llvm.trap() unreachable", "ok:"])
    if result == "ptr":
        lines.extend(["%p = inttoptr i64 %r to ptr", "ret ptr %p"])
    else:
        lines.append("ret void" if result == "void" else f"ret {result} %r")
    return "\n".join(lines + ["}"])


def checked(sdk, work):
    packages = work / "packages"
    shutil.copytree(SOURCE, packages / "@naxus/list", ignore=shutil.ignore_patterns("*.c"))
    shutil.copy2(ROOT / "src/standard/list-buffer.nx", packages / "@naxus/list")
    methods = sorted({(m, n) for _, _, m, n in exports()})
    calls = [f"this.storage.{m}({', '.join(['u64(0)'] * n)});" for m, n in methods]
    entry = work / "main.nx"
    entry.write_text("import { ListStorage } from '@naxus/list/list-storage';\n"
                     "class App { constructor(private storage: ListStorage) {} run() {\n"
                     + "\n".join(calls) + "\nreturn 0.0; } }\n")
    path = work / "checked.ll"
    subprocess.run([sdk / "bin/naxus-compiler", "compile", entry, packages, path], check=True, cwd=work)
    ir = path.read_text()
    assert "@naxus_list_" not in ir and "@naxus_map_" not in ir
    assert ir.count("define i32 @main(") == 1
    graph = {}
    for body in ir.split("define internal ")[1:]:
        fn = body.split("define ")[0]
        name = fn.split("@", 1)[1].split("(")[0]
        if name.startswith("ListStorage."):
            graph[name] = re.findall(r'call [^ ]+ @([^ (]+)\(', fn)
            assert fn.count("call ") == len(graph[name]) and "invoke " not in fn
    allowed = set(re.findall(r'function (\w+)\(', (SOURCE / "memory-ffi.nx").read_text()))
    visited = set()

    def visit(name, stack):
        if name in visited or name in allowed or name == "llvm.trap":
            return
        assert name in graph and name not in stack, (name, stack)
        for child in graph[name]:
            visit(child, stack + [name])
        visited.add(name)

    for method, count in methods:
        visit("ListStorage." + method + "$" + ".u64" * count, [])
    assert visited == set(graph)
    module = work / "bridge.ll"
    module.write_text(ir + "\n" + "\n".join(bridge(*args) for args in exports()))
    return module


def member(sdk, work, tracked=False):
    work.mkdir()
    module = checked(sdk, work)
    raw = work / "raw.ll"
    linked = work / "linked.bc"
    output = work / "list.ll"
    flags = ["-include", ROOT / "scripts/track-alloc.h"] if tracked else []
    sysroot = subprocess.check_output(["xcrun", "--show-sdk-path"], text=True).strip()
    subprocess.run(["clang", "-isysroot", sysroot, "-I", sdk / "runtime", *flags, "-O0",
                    "-mcpu=generic", "-Xclang", "-disable-O0-optnone", "-emit-llvm", "-S", SOURCE / "raw-memory.c",
                    "-o", raw], check=True)
    # Use the host's actual layout when linking the target-neutral compiler IR.
    target = [s for s in raw.read_text().splitlines() if s.startswith("target ")]
    ir = module.read_text()
    assert len(target) == 2 and "target datalayout" not in ir and "target triple" not in ir
    module.write_text("\n".join([*target, ir]))
    subprocess.run(["llvm-link", raw, module, "-o", linked], check=True)
    public = {name for name, *_ in exports()}
    # Drop the artificial entry and internalize the byte operations. Expose
    # only the existing ABI. Promote local variables and fold constant offsets
    # before the final Debug or Release code generation, with no IR patching.
    subprocess.run(["opt", *storage_lowering(public),
                    "-S", linked, "-o", output], check=True)
    ir = output.read_text()
    assert "@main(" not in ir and "@naxus_map_" not in ir
    assert not re.search(r'\bcall\b[^\n]*@naxus_list_', ir)
    assert set(re.findall(r'define [^@]*@(naxus_list_\w+)\(', ir)) == public
    return output


def lowering(public):
    local = "function(sroa,early-cse,instcombine,jump-threading,simplifycfg)"
    passes = ("internalize,globaldce,always-inline," + local +
              ",cgscc(function-attrs,inline)," + local +
              ",ipsccp,globalopt,deadargelim," + local + ",globaldce,verify")
    return ["-passes=" + passes, "-inline-threshold=1200",
            "-internalize-public-api-list=" + ",".join(sorted(public))]


def storage_lowering(public):
    # Fold byte-copy sizes after inlining and lift invariant loads out
    # of search loops. Apply the same passes to the C comparison unit.
    args = lowering(public)
    args[0] += (",function(lower-constant-intrinsics,instcombine,loop-rotate,"
                "loop-mssa(licm),gvn,dse,instcombine,simplifycfg),globaldce,verify")
    return args


def prepare(sdk, work):
    trial = work / "trial"
    shutil.copytree(sdk, trial)
    unit = member(sdk, work / "member")
    for suffix, opt in (("_debug", "-O0"), ("", "-O2")):
        archive = trial / "lib" / f"libnaxus_core{suffix}.a"
        obj = work / "list.o"
        subprocess.run([CC, "-Wno-override-module", opt, "-c", unit, "-o", obj], check=True)
        symbols = subprocess.check_output(["nm", "-gUj", obj], text=True).splitlines()
        assert sorted(symbols) == sorted("_" + n for n, *_ in exports())
        imports = subprocess.check_output(["nm", "-uj", obj], text=True)
        assert "naxus_list_" not in imports and "naxus_map_" not in imports
        subprocess.run(["/usr/bin/ar", "rcs", archive, obj], check=True,
                       env={**os.environ, "ZERO_AR_DATE": "1"})
        original = sdk / "lib" / archive.name
        before = subprocess.check_output(["/usr/bin/ar", "t", original]).splitlines()
        assert before.count(b"list.o") == 1
        assert subprocess.check_output(["/usr/bin/ar", "t", archive]).splitlines() == before
        # The archive index records offsets and is rebuilt by ar.
        for filename in before:
            if filename != b"list.o" and not filename.startswith(b"__.SYMDEF"):
                expected = subprocess.check_output(["/usr/bin/ar", "p", original, filename])
                assert expected and subprocess.check_output(["/usr/bin/ar", "p", archive, filename]) == expected
        table = subprocess.check_output(["nm", "-gUj", archive], text=True).splitlines()
        assert sorted(s[1:] for s in table if s.startswith("_naxus_list_")) == sorted(n for n, *_ in exports())
        assert "_main" not in table and "_nx_load_word" not in table
    run_path(str(Path(__file__).with_name("test-sdk.py")))["checksums"](trial)
    return trial
