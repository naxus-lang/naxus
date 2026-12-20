"""Check diagnostics, ordering, cache independence and linked behavior across job counts."""
from pathlib import Path
from subprocess import run, CalledProcessError
from unittest.mock import patch
import split_build
from tempfile import TemporaryDirectory
from split_build import Builder, ROOT, command
from di_tree import generate
import sys


def compile_result(source, dest, mode, jobs):
    args = [builder.compiler,"compile",source,"-o",dest]
    if mode:
        args.extend(["--emit-units","4","--partition",mode])
    if jobs:
        args.extend(["--parse-jobs",str(jobs)])
    p = run(args,capture_output=True,timeout=30)
    parts = []
    if not p.returncode:
        parts = [(dest/f"unit{i}.ll").read_bytes() for i in range(4)] if mode else [dest.read_bytes()]
    return p.returncode,p.stdout,p.stderr,parts


def execute():
    p = run([exe],cwd=root,capture_output=True,timeout=15)
    assert p.returncode >= 0
    return p.returncode,p.stdout,p.stderr


with TemporaryDirectory() as tmp:
    root = Path(tmp)
    builder = Builder(ROOT/"target/release/naxus",root/"cache")
    dest, exe = root/"units", root/"app"
    sources = sorted((ROOT/"examples").rglob("main.nx"))
    for index, src in enumerate(sources):
        for mode in (None,"hash","di","calls"):
            out = root/f"units-{index}" if mode else root/"app.ll"
            expected = compile_result(src,out,mode,0)
            assert expected[0] == int(src.parent.name=="invalid"), (src,expected[:3])
            for jobs in (2,4):
                assert compile_result(src,out,mode,jobs)==expected,(src,mode,jobs)
    print(len(sources),"examples: IR and diagnostics match",flush=True)

    # A repeated call to the last dependency must change placement, not execution.
    weighted = root/"weighted"
    weighted.mkdir()
    generate(weighted,5,8)
    main = weighted/"main.nx"
    main.write_text(main.read_text().replace("return value;", "return value + this.s4.run();"))
    for mode, expected in [("di", [1,2]), ("calls", [1,4])]:
        result = compile_result(main, dest, mode, 4)
        assert result[0] == 0, result[:3]
        assert [i for i in range(1,5) if f"define double @Service{i:05d}_run(".encode()
                in result[3][1]] == expected
        builder.build(main, exe, [ROOT/"runtime/naxus_rt.c"], jobs=4, partition=mode)
        assert execute() == (230,b"",b"")

    # Inject a failed object task. No link or cache record for that unit is allowed.
    original = split_build.compile_unit

    def fail_one(clang, flags, tools, part, obj, directory, trace=False):
        if obj.name == "1.o":
            raise CalledProcessError(1, [clang, part])
        return original(clang, flags, tools, part, obj, directory, trace)

    before = exe.read_bytes()
    with patch.object(split_build,"compile_unit",fail_one):
        try:
            builder.build(main,exe,[ROOT/"runtime/naxus_rt.c"],jobs=4)
        except CalledProcessError:
            pass
        else:
            raise AssertionError("failed compilation was ignored")
    assert exe.read_bytes()==before
    recovered = builder.build(main,exe,[ROOT/"runtime/naxus_rt.c"],jobs=4)
    assert recovered["reused"] < 4 and execute()==(230,b"",b"")

    tree = root/"tree"
    tree.mkdir()
    generate(tree,100,8)
    source = tree/"main.nx"
    for mode in ("hash","di","calls"):
        for jobs in (4,1,2):
            stats = builder.build(source,exe,[ROOT/"runtime/naxus_rt.c"],jobs=jobs,parse_jobs=jobs,
                                  partition=mode,cache_runtime=True,profile=True)
            assert stats["reused"] == (0 if jobs==4 else 4),stats
            assert execute() == ((4950+3600)%256,b"",b"")
    for damaged in (root/"cache").rglob("*.o"):
        if damaged.name in ("0.o","naxus_rt.o"):
            damaged.write_bytes(b"corrupt")
    stats = builder.build(source,exe,[ROOT/"runtime/naxus_rt.c"],jobs=4,cache_runtime=True)
    assert stats["reused"]==3 and execute()[0]==(4950+3600)%256
    # A nested failure must win over a sibling failure even if the sibling is faster.
    (tree/"service00005.nx").write_text("class Service00005 {\n// end\n")
    (tree/"service00002.nx").write_text("!")
    dest = root/"generated-units"
    expected = compile_result(source,dest,"hash",0)
    assert expected[0]==1 and b"service00005.nx:3" in expected[2],expected[:3]
    for jobs in (1,2,4,8):
        assert compile_result(source,dest,"hash",jobs)==expected
    links = []
    for name in ("rt","list","map","json","io"):
        obj=root/f"{name}.o"
        command(builder.clang,"-c",ROOT/f"runtime/naxus_{name}.c","-o",obj)
        links.append(obj)
    if sys.platform=="darwin":
        links.append("-liconv")
    (root/"input.nx").write_bytes((ROOT/"examples/compiler-mini/self/input.nx").read_bytes())
    (root/"default.txt").write_text("fallback")
    for example in ("cqrs","io/fallback","compiler-mini/self/src","generic-methods","enums","compose"):
        src=ROOT/"examples"/example/"main.nx"
        builder.build(src,exe,links,1,"-O2")
        reference=execute()
        assert reference[0]==0
        for mode in ("hash","di","calls"):
            builder.build(src,exe,links,4,"-O2",jobs=4,parse_jobs=4,partition=mode)
            assert execute()==reference,(mode,example)
    print("parallel AOT, object recovery and first-error ordering passed")
