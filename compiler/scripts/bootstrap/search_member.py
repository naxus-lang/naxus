"""Exercise the borrowed Naxus suffix and index readers in separate SDK members."""
import re
import shutil
import subprocess

from list_member import lowering
from text_readers import borrowed_readers

SUFFIX = "naxus_string_ends_with"
INDEX = "naxus_string_index_of"
POSITIONS = ("naxus_string_length", "naxus_string_byte_offset", "naxus_string_scalar_index",
             "naxus_string_code_point_at", "naxus_string_char_at", "naxus_string_substring")
TAIL = "StringSearch.nonempty$.string.string"
PRESENT = "StringSearch.present$.string.string.i64"
WINDOW = "StringSearch.asciiWindow$.string.string.i64"
MATCHES = "StringSearch.matches$.string.i64.string.i64"
DECODE = "StringScalar.decode$.string.i64.int"
DRIVER = """import { StringSearch } from '@naxus/text/string-search';
class App {
  constructor(private search: StringSearch) {}
  run() {
    if (this.search.ends("a", "b") == 1) { return 1.0; }
    if (this.search.index("a", "b") != -1) { return 2.0; }
    return 0.0;
  }
}
"""

# Keep null views distinct from empty strings. The ordinary Naxus method
# decides what an empty key means. Pass a real initialized exception slot.
BRIDGE = """
define i64 @%ABI%(ptr %text, ptr %key)%ALIGN% {
  %failed = alloca { i1, ptr, i64, i32, i1 }
  %a = icmp eq ptr %text, null
  %view = select i1 %a, ptr null, ptr %key
  %missing = icmp eq ptr %view, null
  br i1 %missing, label %absent, label %compare
absent:
  ret i64 %MISSING%
compare:
  store i1 false, ptr %failed
  %r = call i64 @StringSearch.%METHOD%$.string.string(ptr null, ptr %text, ptr %key, ptr %failed) alwaysinline
  ret i64 %r
}
"""


def read_only_member(work, ir, abi, method, missing, helpers):
    # Keep the empty-key path separate. The Debug index entry crosses a
    # fetch boundary with unaligned placement in small linked programs.
    index = abi == INDEX
    bridge = BRIDGE.replace("%ABI%", abi).replace("%METHOD%", method)
    bridge = bridge.replace("%MISSING%", str(missing)).replace("%ALIGN%", " align 32" if index else "")
    module = work / (abi + "-abi.ll")
    result = work / (abi + ".ll")
    module.write_text(ir + bridge)
    args = lowering([abi])
    args[0] = args[0].replace("-passes=", "-passes=forceattrs,")
    if index:
        args[0] += ",attributor"
        args.append("-force-attribute=" + MATCHES + ":alwaysinline")
        args.append("-force-attribute=" + DECODE + ":noinline")
    for helper in helpers:
        args.append("-force-attribute=" + helper + ":noinline")
    args[0] += (",cgscc(function-attrs,argpromotion),function(sroa,instcombine,simplifycfg),"
                "ipsccp,globalopt,deadargelim,function(sroa,early-cse,instcombine,"
                "jump-threading,simplifycfg,break-crit-edges),verify")
    subprocess.run(["opt", *args, "-S", module, "-o", result], check=True)
    code = result.read_text()
    # Except for the shared decoder each helper has a single caller.
    # No copy, allocation, runtime fallback or exception state may survive.
    expected = dict(zip((abi, *helpers), (*helpers, None)))
    if index:
        expected[DECODE] = None
    methods = re.findall(r'^define [^@\n]+@"?([^"(]+)"?\((.*?)^}', code, re.M | re.S)
    assert len(methods) == code.count("define ") == len(expected)
    assert {name for name, _ in methods} == set(expected)
    assert code.count("@naxus_") == 1
    for name, body in methods:
        target = expected[name]
        calls = re.findall(r'call fastcc [^@\n]*@"([^"]+)"\(', body)
        assert body.count("call ") == len(calls) and "invoke " not in body
        if index and name in (PRESENT, WINDOW):
            assert DECODE in calls, (name, calls)
            calls = [callee for callee in calls if callee != DECODE]
        assert calls == ([target] if target else []), (name, calls)
    if not index:
        assert f'call fastcc i1 @"{TAIL}"(ptr %text, ptr %key)' in code
    assert not re.search(r"\b(?:alloca|store|atomicrmw|cmpxchg)\b", code)
    assert "%failed" not in code
    assert code.count("define internal fastcc ") == len(expected) - 1
    result.write_text(code.replace("define internal fastcc ", "define private fastcc "))
    subprocess.run(["opt", "-passes=verify", "-disable-output", result], check=True)
    return result


def search_members(compiler, work, standard):
    packages = work / "search"
    source = packages / "@naxus/text"
    source.mkdir(parents=True)
    for name in ("naxus.toml", "text-ffi.nx", "string-scalar.nx", "string-search.nx"):
        shutil.copy2(standard / "text" / name, source)
    entry = packages / "main.nx"
    entry.write_text(DRIVER)
    checked = work / "search-checked.ll"
    subprocess.run([compiler, "compile", entry, packages, checked], cwd=work, check=True)
    ir = checked.read_text()
    assert ir.count("define i32 @main(") == 1
    assert "@" + SUFFIX not in ir and "@" + INDEX not in ir
    assert ir.count("define internal i1 @" + TAIL + "(") == 1
    for method in ("ends", "index"):
        assert ir.count(f"define internal i64 @StringSearch.{method}$.string.string(") == 1
    readers = {name.split("$")[0] for name in borrowed_readers(ir)}
    assert {"StringSearch.ends", "StringSearch.nonempty", "StringSearch.commonTail",
            "StringScalar.read", "StringScalar.decode", "StringScalar.replacementWidth", "StringSearch.index",
            "StringSearch.present", "StringSearch.matches", "StringSearch.asciiWindow"} <= readers
    ir = ir.replace("define i32 @main(", "define internal i32 @main(")
    return (read_only_member(work, ir, SUFFIX, "ends", 0, (TAIL,)),
            read_only_member(work, ir, INDEX, "index", -1, (PRESENT, WINDOW)))


def debug_runtime(work, source, flags):
    """Keep unrelated C operations out of Debug links in the search trial."""
    from llvm_object import ir_object

    # Release strips dead functions. Debug loads the whole object, so the
    # existing cursor and comparison code must be independently selectable.
    # Compile once, including the TLS slot. Never clone storage across units.
    common = ("ascii_run", "scalar_width", "shared_text", "copy_string", "allocate_string", "scratch")
    aliases = ["-D" + key + "=nx_text_" + key for key in common]
    sysroot = subprocess.check_output(["xcrun", "--show-sdk-path"], text=True).strip()
    bundle = work / "runtime.ll"
    subprocess.run(["clang", "-isysroot", sysroot, "-mcpu=generic", "-S", "-emit-llvm", "-O0",
                    *flags, *aliases, source, "-o", bundle], check=True)
    ir = bundle.read_text()
    public = set(re.findall(r"^define (?!internal |private )[^@\n]+@([^ (]+)\(", ir, re.M))
    cursor = (*POSITIONS, "nx_text_matches_at", "nx_text_next_scalar", "seek_boundary")
    equal = ("naxus_string_eq",)
    assert set((*POSITIONS, *equal)) <= public
    assert not {SUFFIX, INDEX}.intersection(public)
    assert ir.count("@nx_text_scratch = internal thread_local global ") == 1
    result = []
    for name, functions in (("rt_native", cursor + equal), ("text_positions", cursor),
                            ("text_equal", equal)):
        core = name == "rt_native"
        extracted = work / (name + "-extracted.ll")
        member = work / (name + ".ll")
        select = ["--func=" + key for key in functions]
        if core:
            select.append("--delete")
        subprocess.run(["llvm-extract", "--keep-const-init", *select, "-S", bundle,
                        "-o", extracted], check=True)
        # Extraction promotes referenced locals. Keep only the necessary
        # hidden imports and restore local linkage for all constants.
        keep = public | ({"nx_text_" + key for key in common} if core else set())
        subprocess.run(["opt", "-passes=internalize,globaldce,verify",
                        "-internalize-public-api-list=" + ",".join(sorted(keep)),
                        "-S", extracted, "-o", member], check=True)
        code = member.read_text()
        assert not re.search(r"^@\.str.* = (?:external|hidden) ", code, re.M)
        assert ("@nx_text_scratch = hidden thread_local global " in code) == core
        obj = member.with_suffix(".o")
        ir_object(member, obj, "-O0")
        result.append(obj)
    return result


def trial_sdk(sdk, work, source):
    """Replace both search operations only in a private development SDK."""
    from llvm_object import CC, ir_object

    members = search_members(sdk / "bin/naxus-compiler", work, source / "standard")
    trial = shutil.copytree(sdk, work / "search-sdk")
    runtime = work / "rt_native.o"
    objects = {member: member.with_suffix(".o") for member in members}
    for suffix, opt in (("_debug", "-O0"), ("", "-O2")):
        archive = trial / "lib" / f"libnaxus_core{suffix}.a"
        table = subprocess.check_output(["/usr/bin/ar", "t", archive], text=True).splitlines()
        assert table.count(runtime.name) == 1 and all(obj.name not in table for obj in objects.values())
        assert table.count("naxus_string_bytes.o") == 1
        flags = ["-DNX_SPLIT_DECIMAL"] if "decimal.o" in table else []
        flags += ["-DNX_STANDARD_BYTES", "-DNX_STANDARD_SEARCH"]
        core = source / "runtime/naxus_rt_native.c"
        if suffix:
            units = debug_runtime(work, core, flags)
        else:
            subprocess.run([CC, opt, *flags, "-c", core, "-o", runtime], check=True)
            units = [runtime]
        for member, obj in objects.items():
            ir_object(member, obj, opt)
        subprocess.run(["/usr/bin/ar", "rcs", archive, *units, *objects.values()], check=True)
    return trial
