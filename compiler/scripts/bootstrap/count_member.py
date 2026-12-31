"""Build the counted UTF-8 view without pulling in the arena or slice owners."""
import re
import shutil
import subprocess

from list_member import bridge, lowering
from text_readers import READERS, bind_readers, bind_words, borrowed_readers

LENGTH = "naxus_string_length"
COLD = "StringCursor.countUncached$.u64.u64"
DRIVER = """import { StringPositions } from '@naxus/text/string-positions';
import { StringScalar } from '@naxus/text/string-scalar';
import { StringCursor } from '@naxus/text/string-cursor';
class App {
  constructor(private positions: StringPositions, private scalar: StringScalar, private cursor: StringCursor) {}
  run() {
    this.positions.countTail("A", 0);
    this.scalar.read("A", 0);
    this.cursor.count(u64(0), u64(0));
    return 0.0;
  }
}
"""


def count_member(compiler, work, standard):
    packages = work / "count"
    source = packages / "@naxus/text"
    source.mkdir(parents=True)
    for name in ("naxus.toml", "text-ffi.nx", "string-positions.nx", "string-scalar.nx"):
        shutil.copy2(standard / "text" / name, source)
    for name in ("string-cursor", "string-storage", "string-view", "borrowed-ffi", "word-ffi",
                 "text-arena", "text-buffer", "text-cursor"):
        shutil.copy2(standard / "text/storage" / (name + ".nx"), source)
    shutil.copy2(standard / "list/memory-ffi.nx", source)
    entry = packages / "main.nx"
    entry.write_text(DRIVER)
    checked = work / "count-checked.ll"
    subprocess.run([compiler, "compile", entry, packages, checked], cwd=work, check=True)
    ir = checked.read_text()
    assert ir.count("define i32 @main(") == 1
    assert borrowed_readers(ir) == {"StringPositions.countTail$.string.i64", "StringScalar.read$.string.i64",
                                    "StringScalar.decode$.string.i64.int"}
    methods = re.findall(r"define internal \w+ @(String(?:Cursor|View|Storage)\.[^(]+)\((.*?)(?=define |$)", ir, re.S)
    names = {name for name, _ in methods}
    assert {name.split("$")[0] for name in names} == {
        "StringCursor.count", "StringCursor.countUncached", "StringCursor.asciiRun",
        "StringView.length", "StringView.data",
        "StringStorage.asciiPrefix", "StringStorage.asciiBlocks", "StringStorage.asciiGroup"}
    allowed = {"nx_load_word", "nx_load_word_at", "nx_load_byte", "llvm.trap"}
    graph = {}
    for name, body in methods:
        calls = re.findall(r"call [^ ]+ @([^ (]+)\(", body)
        assert body.count("call ") == len(calls) and "invoke " not in body
        allowed_here = allowed | ({"nx_store_word"} if name.startswith("StringCursor.") else set())
        if name == COLD:
            readers = {"nx_view_scalar", "nx_view_count"}
            assert readers <= set(calls)
            allowed_here |= readers
        if name.startswith("StringCursor.asciiRun$"):
            assert "nx_word_first_bit" in calls
            allowed_here |= {"nx_word_first_bit"}
        assert set(calls) <= names | allowed_here, (name, calls)
        graph[name] = names.intersection(calls)
    while graph:
        leaves = {name for name, calls in graph.items() if not calls}
        assert leaves, graph
        graph = {name: calls - leaves for name, calls in graph.items() if name not in leaves}

    # The reader adapter only borrows the view for the duration of this call.
    ir = bind_readers(ir, {name: READERS[name] for name in ("nx_view_count", "nx_view_scalar")})
    module = work / "count.ll"
    raw = work / "raw.ll"
    target = [line for line in raw.read_text().splitlines() if line.startswith("target ")]
    assert len(target) == 2
    wrapper = bridge(LENGTH, "wpp", "count", 2, owner="StringCursor")
    module.write_text("\n".join([*target, bind_words(ir, target), wrapper]))
    linked = work / "count.bc"
    subprocess.run(["llvm-link", raw, module, "-o", linked], check=True)
    args = lowering([LENGTH])
    args[0] = args[0].replace("-passes=", "-passes=forceattrs,")
    args[0] += (",function(sroa,early-cse,instcombine,gvn,jump-threading,simplifycfg,break-crit-edges),"
                "cgscc(argpromotion),function(sroa,early-cse,instcombine),ipsccp,globalopt,deadargelim,"
                "function(instcombine,simplifycfg,tailcallelim),globaldce,verify")
    args.append("-force-attribute=" + COLD + ":noinline")
    args.append("-force-attribute=StringStorage.asciiPrefix$.u64.u64:alwaysinline")
    args.append("-force-attribute=StringCursor.asciiRun$.u64.u64:alwaysinline")
    result = work / (LENGTH + ".ll")
    subprocess.run(["opt", *args, "-S", linked, "-o", result], check=True)
    code = result.read_text()
    assert not re.search(r"\b(?:alloca|invoke|atomicrmw|cmpxchg)\b", code)
    intrinsics = re.findall(r"call [^@\n]+@llvm\.(?:ct[lt]z\.i64|assume)\(", code)
    assert code.count("call ") == 1 + len(intrinsics) and f'call fastcc i64 @"{COLD}"(' in code
    assert set(re.findall(r'^define [^@]*@"?([^"(]+)', code, re.M)) == {LENGTH, COLD}
    assert "@nx_" not in code and "%error" not in code
    return result
