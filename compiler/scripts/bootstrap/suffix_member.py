"""Isolate the checked Naxus suffix reader behind its existing borrowed ABI."""
import re
import shutil
import subprocess

from list_member import lowering
from text_readers import borrowed_readers

ABI = "naxus_string_ends_with"
TAIL = "StringSearch.nonempty$.string.string"
DRIVER = """import { StringSearch } from '@naxus/text/string-search';
class App {
  constructor(private search: StringSearch) {}
  run() {
    if (this.search.ends("a", "b") == 1) { return 1.0; }
    return 0.0;
  }
}
"""

BRIDGE = """
define i64 @naxus_string_ends_with(ptr %text, ptr %key) {
  %failed = alloca { i1, ptr, i64, i32, i1 }
  %a = icmp eq ptr %text, null
  %view = select i1 %a, ptr null, ptr %key
  %missing = icmp eq ptr %view, null
  br i1 %missing, label %absent, label %compare
absent:
  ret i64 0
compare:
  store i1 false, ptr %failed
  %r = call i64 @StringSearch.ends$.string.string(ptr null, ptr %text, ptr %key, ptr %failed) alwaysinline
  ret i64 %r
}
"""


def development_suffix(compiler, work, standard):
    packages = work / "suffix"
    source = packages / "@naxus/text"
    source.mkdir(parents=True)
    for name in ("naxus.toml", "text-ffi.nx", "string-scalar.nx", "string-search.nx"):
        shutil.copy2(standard / "text" / name, source)
    entry = packages / "main.nx"
    entry.write_text(DRIVER)
    checked = work / "suffix-checked.ll"
    subprocess.run([compiler, "compile", entry, packages, checked], cwd=work, check=True)
    ir = checked.read_text()
    assert ir.count("define i32 @main(") == 1 and "@" + ABI not in ir
    assert ir.count("define internal i1 @" + TAIL + "(") == 1
    assert ir.count("define internal i64 @StringSearch.ends$.string.string(") == 1
    readers = {name.split("$")[0] for name in borrowed_readers(ir)}
    assert {"StringSearch.ends", "StringSearch.nonempty", "StringSearch.commonTail",
            "StringScalar.read", "StringScalar.replacementWidth"} <= readers
    # Do not reserve the decoder's stack frame when comparing an empty key.
    args = lowering([ABI])
    args[0] = args[0].replace("-passes=", "-passes=forceattrs,")
    # Promote the exception slot only if the optimizer can prove that
    # all readers leave it untouched. The normal call starts with a real
    # initialized slot, even when the nonempty function is not inlined.
    args[0] += (",cgscc(function-attrs,argpromotion),function(sroa,instcombine,simplifycfg),"
                "ipsccp,globalopt,deadargelim,function(sroa,early-cse,instcombine,"
                "jump-threading,simplifycfg,break-crit-edges),verify")
    args.append("-force-attribute=" + TAIL + ":noinline")
    module = work / "suffix-abi.ll"
    result = work / (ABI + ".ll")
    ir = ir.replace("define i32 @main(", "define internal i32 @main(")
    module.write_text(ir + BRIDGE)
    subprocess.run(["opt", *args, "-S", module, "-o", result], check=True)
    code = result.read_text()
    assert code.count("define ") == 2 and code.count("@naxus_") == 1
    assert "@" + ABI + "(" in code and f'call fastcc i1 @"{TAIL}"(ptr %text, ptr %key)' in code
    assert code.count("call ") == 1 and "invoke " not in code
    assert not re.search(r"\b(?:alloca|store|atomicrmw|cmpxchg)\b", code)
    assert "%failed" not in code
    # Keep implementation names private to the object. Preserve the
    # external spelling and calling convention of the public ABI.
    assert code.count("define internal fastcc ") == 1
    result.write_text(code.replace("define internal fastcc ", "define private fastcc "))
    subprocess.run(["opt", "-passes=verify", "-disable-output", result], check=True)
    return result


def trial_sdk(sdk, work, source):
    """Replace the suffix implementation only in a private development SDK."""
    from llvm_object import CC, ir_object

    member = development_suffix(sdk / "bin/naxus-compiler", work, source / "standard")
    trial = shutil.copytree(sdk, work / "suffix-sdk")
    runtime = work / "rt_native.o"
    obj = work / (ABI + ".o")
    for suffix, opt in (("_debug", "-O0"), ("", "-O2")):
        archive = trial / "lib" / f"libnaxus_core{suffix}.a"
        table = subprocess.check_output(["/usr/bin/ar", "t", archive], text=True).splitlines()
        assert table.count(runtime.name) == 1 and obj.name not in table
        assert table.count("naxus_string_bytes.o") == 1
        flags = ["-DNX_SPLIT_DECIMAL"] if "decimal.o" in table else []
        subprocess.run([CC, opt, "-DNX_STANDARD_BYTES", "-DNX_STANDARD_SUFFIX", *flags,
                        "-c", source / "runtime/naxus_rt_native.c", "-o", runtime], check=True)
        ir_object(member, obj, opt)
        subprocess.run(["/usr/bin/ar", "rcs", archive, runtime, obj], check=True)
    return trial
