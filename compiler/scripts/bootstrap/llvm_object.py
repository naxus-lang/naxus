"""Hand optimized LLVM 20 members to the native Clang and its sanitizers."""
from functools import lru_cache
import os
import re
import subprocess

CC = "/usr/bin/clang"


@lru_cache(maxsize=1)
def supports_samesign():
    # Test the reader itself. An Xcode version is not an LLVM IR version.
    probe = b"define i1 @compare(i64 %a, i64 %b) { %r = icmp samesign ult i64 %a, %b ret i1 %r }\n"
    args = [CC, "-Wno-override-module", "-x", "ir", "-c", "-", "-o", os.devnull]
    result = subprocess.run(args, input=probe, stderr=subprocess.PIPE)
    if result.returncode == 0:
        return True
    if b"expected icmp predicate" not in result.stderr:
        raise RuntimeError(result.stderr.decode(errors="replace"))
    subprocess.run(args, input=probe.replace(b"icmp samesign ", b"icmp "), check=True)
    return False


def native_ir(source):
    # LLVM 20 may infer that the operands have the same sign. This flag
    # adds no operation on defined inputs. Older Apple Clang readers accept
    # the same predicate and operands without the optional assertion.
    # Keep opt's verified output intact. Use the host ASan for both the
    # instrumented object and its caller: upstream ASan has a different ABI.
    if supports_samesign():
        return source
    ir = source.read_bytes()
    compatible, count = re.subn(
        rb"(?m)^([ \t]*%[-.$A-Za-z_0-9]+ = icmp )samesign (?=(?:eq|ne|[us][lg][te]) )", rb"\1", ir)
    if not count:
        return source
    target = source.with_suffix(".native.ll")
    target.write_bytes(compatible)
    subprocess.run(["llvm-as", target, "-o", os.devnull], check=True)
    return target


def ir_object(source, output, level, *flags):
    subprocess.run([CC, level, "-Wno-override-module", *flags,
                    "-c", native_ir(source), "-o", output], check=True)
