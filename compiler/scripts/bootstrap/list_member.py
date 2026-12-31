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
READ = "naxus_list_ptr_get"
UNITS = {"list-read": READ, "list-length": "naxus_list_ptr_len",
         "list-replace": "naxus_list_ptr_replace",
         "list-append": "naxus_list_ptr_push", "list-try-append": "naxus_list_ptr_try_push",
         "list-drop": "naxus_list_ptr_free", "list-clone": "naxus_list_ptr_clone",
         "list-value-push": "naxus_list_value_push",
         "list-string-clone": "naxus_list_string_clone",
         "list-pop": "naxus_list_ptr_pop", "list-take": "naxus_list_ptr_take_at",
         "list-string-get": "naxus_list_string_get_cstr",
         "list-string-len": "naxus_list_string_len",
         "list-ptr-new": "naxus_list_ptr_new", "list-ptr-in": "naxus_list_ptr_in"}
UNITS.update({f"list-{kind}-{op}": f"naxus_list_{kind}_{op}"
              for kind in ("int", "bool", "f64")
              for op in ("new", "in", "free", "len", "get", "set", "clone", "pop", "push", "remove")})

UNITS.update({f"list-{kind}-reserve": f"naxus_list_{kind}_reserve"
              for kind in ("int", "bool", "f64", "string", "boxed", "ptr")})

UNITS.update({f"list-string-{op.replace('_', '-')}": "naxus_list_string_" + op
              for op in ("new", "in", "push", "push_cstr", "set", "pop", "remove", "free")})
UNITS["list-string-view"] = "naxus_list_string_get"

# Match the order of the three scalar scans formerly in list.o. They are
# independent members so that a single lookup cannot pull in another type.
SCALAR_SCANS = tuple(f"list-{kind}-remove" for kind in ("int", "f64", "bool"))
SCAN_SYMBOLS = {UNITS[key] for key in SCALAR_SCANS}


def archive_units(core, units):
    pos = core.index("list.c")
    scans = tuple(name + ".ll" for name in SCALAR_SCANS)
    rest = tuple(name for name in units if name not in scans)
    return core[:pos] + scans + core[pos + 1:] + rest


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
        ("string_get", "ipwp", "stringView"), ("string_pop", "pp", "stringPop"),
        ("boxed_reserve", "ipw", "wordReserve"),
        ("ptr_new", "p", "ptrNew"), ("ptr_in", "ppwww", "ptrIn"),
        ("ptr_len", "wp", "length"), ("ptr_get", "ppw", "ptrGet"),
        ("ptr_push", "ipp", "ptrPush"), ("ptr_try_push", "ipp", "ptrPush"),
        ("value_push", "ippww", "valuePush"), ("ptr_reserve", "ipwww", "ptrReserve"),
        ("ptr_pop", "pp", "ptrPop"), ("ptr_take_at", "ppw", "ptrTakeAt"),
        ("ptr_replace", "ppwp", "ptrReplace"), ("ptr_free", "vpp", "ptrFree"),
        ("ptr_clone", "ppp", "ptrClone"),
    ):
        yield "naxus_list_" + name, signature, method, len(signature) - 1


def bridge(name, signature, method, count, owner="ListStorage", *, alignment=None, non_leaf=False):
    result = TYPES[signature[0]]
    params = [TYPES[t] for t in signature[1:]]
    fields = ", ".join(f"{ty} %a{i}" for i, ty in enumerate(params))
    align = f" align {alignment}" if alignment else ""
    frame = ' "frame-pointer"="non-leaf"' if non_leaf else ""
    lines = [f"define {result} @{name}({fields}){frame}{align} {{",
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


def checked(work, compiler, source, public):
    packages = work / "packages"
    shutil.copytree(source, packages / "@naxus/list", ignore=shutil.ignore_patterns("*.c"))
    if source == SOURCE:
        shutil.copy2(ROOT / "src/standard/list-buffer.nx", packages / "@naxus/list")
    bindings = [item for item in exports() if item[0] in public]
    methods = sorted({(m, n) for _, _, m, n in bindings})
    calls = [f"this.storage.{m}({', '.join(['u64(0)'] * n)});" for m, n in methods]
    entry = work / "main.nx"
    entry.write_text("import { ListStorage } from '@naxus/list/list-storage';\n"
                     "class App { constructor(private storage: ListStorage) {} run() {\n"
                     + "\n".join(calls) + "\nreturn 0.0; } }\n")
    path = work / "checked.ll"
    subprocess.run([compiler, "compile", entry, packages, path], check=True, cwd=work)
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
    allowed = set(re.findall(r'function (\w+)\(', (source / "memory-ffi.nx").read_text()))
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
    # Avoid splitting the unoptimized scalar length accessors across
    # 64-byte boundaries. Keep the ordinary alignment for row operations.
    entries = []
    for name, sig, method, count in bindings:
        # Preserve the platform C alignment and non-leaf frame for scans
        # with one memmove. Avoid adding padding between adjacent scans.
        if name in SCAN_SYMBOLS:
            entries.append(bridge(name, sig, method, count, non_leaf=True))
        else:
            alignment = 64 if method == "length" and name != UNITS["list-length"] else 16
            entries.append(bridge(name, sig, method, count, alignment=alignment))
    module.write_text(ir + "\n" + "\n".join(entries))
    return module


def member(sdk, work, tracked=False, *, compiler=None, source=SOURCE, public=None):
    work.mkdir()
    if public is None:
        public = {name for name, *_ in exports()}
    module = checked(work, compiler or sdk / "bin/naxus-compiler", source, public)
    raw = work / "raw.ll"
    linked = work / "linked.bc"
    output = work / "list.ll"
    flags = ["-include", ROOT / "scripts/track-alloc.h"] if tracked else []
    sysroot = subprocess.check_output(["xcrun", "--show-sdk-path"], text=True).strip()
    # Emit unoptimized input without clang's explicit -O0 noinline markers
    # on the header's inline allocation and release functions.
    subprocess.run(["clang", "-isysroot", sysroot, "-I", sdk / "runtime", *flags, "-O1",
                    "-mcpu=generic", "-Xclang", "-disable-llvm-passes", "-emit-llvm", "-S", source / "raw-memory.c",
                    "-o", raw], check=True)
    # Use the host's actual layout when linking the target-neutral compiler IR.
    target = [s for s in raw.read_text().splitlines() if s.startswith("target ")]
    ir = module.read_text()
    assert len(target) == 2 and "target datalayout" not in ir and "target triple" not in ir
    module.write_text("\n".join([*target, ir]))
    subprocess.run(["llvm-link", raw, module, "-o", linked], check=True)
    # Drop the artificial entry and internalize the byte operations. Expose
    # only the existing ABI. Promote local variables and fold constant offsets
    # before the final Debug or Release code generation, with no IR patching.
    subprocess.run(["opt", *list_lowering(public),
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


def list_lowering(public):
    args = storage_lowering(public)
    # Like grow_int_push and grow_ptr_push in the reference, keep the
    # allocator off the stack of a successful append with spare capacity.
    args[0] = args[0].replace("-passes=", "-passes=forceattrs,")
    args.append("-force-attribute=ListStorage.growAndAppend$.u64.u64.u64:noinline")
    args.append("-force-attribute=ListStorage.growScalar$.u64.u64.u64.u64:noinline")
    args.append("-force-attribute=ListStorage.growByte$.u64.u64:noinline")
    args.append("-force-attribute=ListStorage.growStorage$.u64.u64.u64.u64:alwaysinline")
    # The shared growth method has a read-only failure flag after inlining.
    # Promote the private parameter before folding its constant false input.
    args[0] += (",cgscc(argpromotion),function(sroa,instcombine,simplifycfg),"
                "ipsccp,deadargelim,function(instcombine,simplifycfg),globaldce,verify")
    # Keep allocation and growth off the reserved packed-row path.
    for helper in ("expandRows", "boxRow"):
        args.append(f"-force-attribute=ListStorage.{helper}$.u64.u64.u64.u64:noinline")
    # Give inline header helpers the same treatment as raw-memory.c.
    for name in ("nx_zero", "nx_storage", "nx_valid_alignment", "nx_release"):
        args.append("-force-attribute=" + name + ":alwaysinline")
    # Keep allocation and copying off the path for capacity already held.
    for helper in ("reserveRows$.u64.u64.u64.u64", "reserveTable$.u64.u64"):
        args.append("-force-attribute=ListStorage." + helper + ":noinline")
    # Keep a single copy operation for both terminated and counted views.
    args.append("-force-attribute=ListStorage.copyView$.u64.u64:noinline")
    args[0] += (",cgscc(argpromotion),ipsccp,deadargelim,"
                "function(instcombine,tailcallelim,simplifycfg),globaldce,verify")
    return args


def development_units(sdk, work, *, compiler=None, source=SOURCE):
    # Check and optimize the methods together. Split the resulting module
    # before code generation so even a Debug link extracts only used operations.
    unit = member(sdk, work, compiler=compiler, source=source, public=set(UNITS.values()))
    paths = {}
    for key, symbol in UNITS.items():
        path = work / (key + ".ll")
        subprocess.run(["opt", "-passes=internalize,globaldce,verify",
                        "-internalize-public-api-list=" + symbol, "-S", unit, "-o", path], check=True)
        ir = path.read_text()
        assert set(re.findall(r'define [^@]*@(naxus_list_\w+)\(', ir)) == {symbol}
        if key in ("list-read", "list-length", "list-int-get") or key.endswith("-len"):
            # Read-only units depend on neither the heap nor other operations.
            assert ir.count("define ") == 1
            body = ir.split("define ")[1].split("}")[0]
            assert not re.search(r"\b(call|invoke|store|atomicrmw|cmpxchg)\b", body)
        if key in ("list-append", "list-try-append", "list-value-push"):
            # A reserved append does not need to save an error object for
            # an allocator call in a disjoint branch.
            assert not re.search(r"\balloca\b", ir.split("@" + symbol + "(")[1].split("\n}")[0])
        paths[key + ".ll"] = path
    return paths


def codegen_flags(unit, level):
    # In the Debug scalar scan keep the cursor in a register across the
    # loop back edge. The member still uses -O0, like string equality.
    if level == 0 and Path(unit).stem in SCALAR_SCANS:
        return ["-mllvm", "-optimize-regalloc=1"]
    return []


def tracked_sources(sdk, work, implementation):
    """Instrument the reference, development selection or all Naxus methods."""
    from llvm_object import native_ir
    assert implementation in ("C", "development", "Naxus")
    runtime = sdk / "runtime"
    sources = [runtime / "naxus_list.c"]
    if implementation != "C":
        selection = set(UNITS.values()) if implementation == "development" else None
        source = member(sdk, work / "tracked", tracked=True, public=selection)
        # As in test-allocators.py, ask clang to instrument IR loads as well.
        ir = re.sub(r"^(define [^\n]*?) \{$", r"\1 sanitize_address {", source.read_text(), flags=re.M)
        assert "sanitize_address" in ir
        source.write_text(ir)
        source = native_ir(source)
        sources = [source]
    return sources


def prepare(sdk, work):
    from llvm_object import ir_object
    trial = work / "trial"
    shutil.copytree(sdk, trial)
    expected = {name for name, *_ in exports()}
    assert len(UNITS) == len(expected) and set(UNITS.values()) == expected
    # Rebuild all operations from checked Naxus in a private copy. A source
    # SDK has one C member instead of a member per operation.
    units = development_units(sdk, work / "members")
    names = {(key + ".o").encode() for key in UNITS}
    for suffix, level in (("_debug", 0), ("", 2)):
        archive = trial / "lib" / f"libnaxus_core{suffix}.a"
        original = sdk / "lib" / archive.name
        before = subprocess.check_output(["/usr/bin/ar", "t", original]).splitlines()
        split = b"list-read.o" in before
        assert before.count(b"list.o") == int(not split)
        assert all(before.count(name) == int(split) for name in names)
        if split:
            scans = [(key + ".o").encode() for key in SCALAR_SCANS]
            first = before.index(scans[0])
            assert before[first:first + len(scans)] == scans
        objects = []
        for name, source in units.items():
            obj = work / (source.stem + ".o")
            ir_object(source, obj, f"-O{level}", *codegen_flags(name, level))
            expected_symbol = "_" + UNITS[source.stem]
            assert subprocess.check_output(["nm", "-gUj", obj], text=True).splitlines() == [expected_symbol]
            imports = subprocess.check_output(["nm", "-uj", obj], text=True)
            assert "naxus_list_" not in imports and "naxus_map_" not in imports
            objects.append(obj)
        if not split:
            subprocess.run(["/usr/bin/ar", "d", archive, "list.o"], check=True)
        subprocess.run(["/usr/bin/ar", "rcs", archive, *objects], check=True,
                       env={**os.environ, "ZERO_AR_DATE": "1"})
        expected_names = before.copy()
        if not split:
            expected_names.remove(b"list.o")
            expected_names.extend(item.name.encode() for item in objects)
        assert subprocess.check_output(["/usr/bin/ar", "t", archive]).splitlines() == expected_names
        # The archive index records offsets and is rebuilt by ar.
        for filename in before:
            if filename == b"list.o" or filename.startswith(b"__.SYMDEF"):
                continue
            original_bytes = subprocess.check_output(["/usr/bin/ar", "p", original, filename])
            actual = subprocess.check_output(["/usr/bin/ar", "p", archive, filename])
            assert original_bytes and actual == original_bytes, filename
        table = subprocess.check_output(["nm", "-gUj", archive], text=True).splitlines()
        assert sorted(s[1:] for s in table if s.startswith("_naxus_list_")) == sorted(n for n, *_ in exports())
        assert "_main" not in table and "_nx_load_word" not in table
    run_path(str(Path(__file__).with_name("test-sdk.py")))["checksums"](trial)
    return trial
