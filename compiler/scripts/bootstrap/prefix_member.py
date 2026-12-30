"""Build an alternative core archive member using the normal checked standard library."""
import re
import shutil
import subprocess

IMPL = "StringPrefix.matches$.string.string"
ABI = "naxus_string_starts_with"
DRIVER = """import { StringPrefix } from '@naxus/text/string-prefix';
class App {
  constructor(private prefix: StringPrefix) {}
  run() {
    if (this.prefix.matches("日", "日") == 1) { return 0.0; }
    return 1.0;
  }
}"""
# Only the signature, null precondition and the normal hidden arguments are
# adapted. No string data is decoded in the test harness.
BRIDGE = """define i64 @naxus_string_starts_with(ptr %text, ptr %key) {
  %a = icmp eq ptr %text, null
  %view = select i1 %a, ptr null, ptr %key
  %missing = icmp eq ptr %view, null
  br i1 %missing, label %absent, label %compare
absent:
  ret i64 0
compare:
  %r = call i32 @StringPrefix.matches$.string.string(ptr null, ptr %text, ptr %key, ptr null) alwaysinline
  %wide = sext i32 %r to i64
  ret i64 %wide
}
"""


def candidate(compiler, work, packages):
    main = work / "main.nx"
    main.write_text(DRIVER)
    probe = work / "verified.ll"
    subprocess.run([compiler, "compile", main, packages, probe], cwd=work, check=True)
    ir = probe.read_text()
    header = "define internal i32 @" + IMPL + "("
    assert ir.count(header) == 1
    assert "@naxus_string_starts_with" not in ir
    body = ir.split(header)[1].split("define ")[0]
    callees = set(re.findall(r'call [^ ]+ @([^ (]+)\(', body))
    assert callees == {"nx_text_size", "nx_text_byte", "llvm.trap"}, callees
    assert "%cursor" not in body and "alloca ptr" not in body
    # Both zero offsets are dominated by the corresponding empty return.
    # All subsequent loads still have to check their own bounds.
    assert body.count(" = load i8, ptr %data.") == 2
    assert "call i64 @nx_text_byte(" in body
    assert body.count("call ") == len(re.findall(r'call [^ ]+ @[^ (]+\(', body))
    assert not re.search(r'label %(oom|propagate|bounds)\b', body.split("propagate:")[0])
    assert ir.count("define internal i64 @nx_text_byte(") == 1
    byte_load = ir.split("define internal i64 @nx_text_byte(")[1].split("define ")[0]
    assert "call " not in byte_load and "invoke " not in byte_load
    assert ir.count("define internal i64 @nx_text_size(") == 1
    size = ir.split("define internal i64 @nx_text_size(")[1].split("define ")[0]
    assert "call " not in size and "invoke " not in size
    assert ir.count("define i32 @main(") == 1
    member = work / "prefix.ll"
    member.write_text(ir.replace("define i32 @main(", "define internal i32 @main(") + "\n" + BRIDGE)
    return member


def development_prefix(compiler, work, standard):
    packages = work / "isolated"
    text = packages / "@naxus/text"
    text.mkdir(parents=True)
    for name in ("naxus.toml", "text-ffi.nx", "string-prefix.nx"):
        shutil.copy2(standard / "text" / name, text)
    checked = candidate(compiler, work, packages)
    result = work / (ABI + ".ll")
    # Drop the type-checking driver first. Inline only the marked calls,
    # then drop their private copies, even for an unoptimized object.
    subprocess.run(["opt", "-passes=globaldce,always-inline,globaldce,verify",
                    "-S", checked, "-o", result], check=True)
    code = result.read_text()
    assert code.count("define ") == 1 and code.count("@naxus_") == 1
    assert "define i64 @" + ABI + "(" in code
    assert "@main(" not in code and "invoke " not in code
    calls = re.findall(r"call [^ ]+ @([^ (]+)\(", code)
    # Inlining can add lifetime markers for local integer slots.
    assert code.count("call ") == len(calls)
    assert set(calls) <= {"llvm.trap", "llvm.lifetime.start.p0", "llvm.lifetime.end.p0"}
    assert calls.count("llvm.lifetime.start.p0") == calls.count("llvm.lifetime.end.p0")


def installed(sdk):
    selected = []
    for suffix in ("_debug", ""):
        archive = sdk / "lib" / ("libnaxus_core" + suffix + ".a")
        table = subprocess.check_output(["/usr/bin/ar", "t", archive], text=True).splitlines()
        assert table.count(ABI + ".o") + table.count("legacy_prefix.o") == 1
        selected.append(ABI + ".o" in table)
    assert selected[0] == selected[1]
    return selected[0]


def replace(sdk, work, member):
    obj = work / (ABI + ".o" if installed(sdk) else "legacy_prefix.o")
    for suffix, opt in (("_debug", "-O0"), ("", "-O2")):
        archive = sdk / "lib" / ("libnaxus_core" + suffix + ".a")
        subprocess.run(["/usr/bin/clang", "-Wno-override-module", opt, "-c", member, "-o", obj], check=True)
        subprocess.run(["/usr/bin/ar", "rcs", archive, obj], check=True)
        table = subprocess.check_output(["nm", "-g", archive], text=True)
        assert table.count(" T _" + ABI + "\n") == 1
        assert " T _main\n" not in table
