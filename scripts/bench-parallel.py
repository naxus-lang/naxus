"""Profile independent build scenarios and validate their executable results."""
import argparse
from pathlib import Path
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory

from di_tree import generate
from split_build import Builder, ROOT, command

parser = argparse.ArgumentParser()
parser.add_argument("--sizes", type=int, nargs="+", default=[100, 1000, 5000])
parser.add_argument("--runs", type=int, default=3)
parser.add_argument("--opt", choices=["0","2"], default="2")
parser.add_argument("--scale", action="store_true", help="vary units and jobs separately")
parser.add_argument("--large",action="store_true",help="limit to a four-way DI build")
parser.add_argument("--shared",action="store_true",help="add a common provider called by every leaf")
args = parser.parse_args()
assert min(args.sizes) >= 6 and args.runs > 0
configs = [(4,1,1,"hash"),(4,4,1,"hash"),(4,4,4,"hash"),(4,4,4,"di"),(4,4,4,"calls")]
if args.scale:
    configs = [(n,j,p,"di") for n,j,p in [(2,2,2),(4,1,1),(4,2,2),(4,4,4),(8,4,4),(8,8,8),(16,8,8),(32,8,8)]]
if args.large:
    configs = [(4,4,4,"di")]
columns = "nx_work_read nx_work_lex nx_work_parse nx_load nx_resolve nx_check nx_emit nx_write front optimizer codegen objects link total".split()
print("files units jobs parse mode case reused", *columns, flush=True)
with TemporaryDirectory() as tmp:
    root = Path(tmp)
    opt = "-O" + args.opt
    for size in args.sizes:
        folder = root / str(size)
        folder.mkdir()
        leaf = generate(folder, size, 8)
        source, center = folder/"main.nx", folder/"service00001.nx"
        shared = folder/"shared.nx"
        callers = []
        if args.shared:
            shared.write_text("class Shared { read(): double { return 0.0; } }")
            for path in sorted(folder.glob("service*.nx")):
                text = path.read_text()
                if "constructor(" in text:
                    continue
                callers.append(path)
                path.write_text("import { Shared } from './shared.nx';\n" +
                                text.replace("  run()", "  constructor(private shared: Shared) {}\n  run()")
                                    .replace("return value;", "return value + this.shared.read();"))
        original = {path:path.read_text() for path in (source, center, leaf)}
        if callers:
            original.update({path:path.read_text() for path in [shared,*callers]})
        exe = folder/"app"
        expected = size*(size-1)//2 + size*36
        rows = {}
        for trial in range(args.runs):
            for config in configs[trial%len(configs):] + configs[:trial%len(configs)]:
                units,jobs,parse,mode = config
                builder = Builder(ROOT/"target/release/naxus", folder/f"{trial}-{units}-{jobs}-{parse}-{mode}")
                rt = folder/"rt.o"
                if not rt.exists():
                    command(builder.clang, opt, "-c", ROOT/"runtime/naxus_rt.c", "-o", rt)
                for path, data in original.items():
                    path.write_text(data)
                cases = [("cold",0),("hit",0),("leaf",1),("center",2),("signature",3)]
                if callers:
                    cases = [("cold",0),("hit",0),("shared",len(callers)),("api",2*len(callers))]
                for case, change in cases:
                    if case == "shared":
                        shared.write_text(original[shared].replace("0.0","1.0"))
                    if case == "api":
                        shared.write_text("class Shared { read(delta: double): double { return 1.0 + delta; } }")
                        for path in callers:
                            path.write_text(original[path].replace("shared.read()", "shared.read(1.0)"))
                    if case == "leaf":
                        leaf.write_text(original[leaf].replace(f"value = {size-1}.0;", f"value = {size}.0;"))
                    if case == "center":
                        center.write_text(original[center].replace("let value = 1.0;", "let value = 2.0;"))
                    if case == "signature":
                        center.write_text(center.read_text().replace("run()", "run(delta: double)", 1)
                                          .replace("let value = 2.0;", "let value = 2.0 + delta;"))
                        source.write_text(original[source].replace("this.s1.run()", "this.s1.run(1.0)"))
                    stats = builder.build(source, exe, [rt], units,opt,jobs=jobs,parse_jobs=parse,partition=mode,profile=True)
                    p = run([exe],capture_output=True,timeout=30)
                    assert p.returncode == (expected+change)%256 and not p.stdout and not p.stderr, (config,case,p)
                    if case in ("cold","hit"):
                        assert stats["reused"] == (0 if case=="cold" else units)
                    rows.setdefault((config,case),[]).append(stats)
                    if trial == args.runs-1:
                        values = rows[config,case]
                        print(size,*config,case,stats["reused"],
                              *(f"{median(v[k] for v in values)/1e6:.2f}" for k in columns),flush=True)
