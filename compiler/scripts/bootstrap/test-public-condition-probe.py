"""Trace pre-serialization public items in an isolated compiler, including a consumer-only mutation."""
import os
from pathlib import Path
from publication_fixture import approve
import public_references
import runpy
import shutil
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
fixtures = runpy.run_path(str(HERE / "test-public-conditions.py"))
run, write = fixtures["run"], fixtures["write"]


def compiler(sdk, top):
    # Build a real Naxus compiler with test-only observers. No debug
    # protocol, test flag or additional output is linked into the SDK.
    for name in ("compiler", "tooling"):
        shutil.copytree(ROOT / name / "src", top / name / "src")
        shutil.copy(ROOT / name / "naxus.toml", top / name)
    write(top / "naxus.workspace.toml", '[packages]\ncompiler="compiler"\ntooling="tooling"\n')
    public_references.observe_calls(top / "compiler/src")
    source = top / "compiler/src/source/public-definition.nx"
    original = source.read_text()
    needle = "g.confirmMember(i, member, g.methodLimit(file, member));"
    assert original.count(needle) == 1
    source.write_text(original.replace(needle, """
              let route = g.publication(i);
              let inferred = g.methodLimit(file, member);
              if (route.entry > 0) {
                if (g.path(0).contains("/mutation/")) { inferred = 15; }
              }
              g.confirmMember(i, member, inferred);
              let item = g.publicMember(g.publicMemberIndex(i, member));
              console.log("item", route.key, g.wordAt(file, member), route.declared, route.inherited,
                route.inferred, route.promised, route.available, item.inferred, item.effective);
            """))
    subprocess.run([sdk / "bin/naxus-compiler", "build", top / "compiler/src/main.nx", sdk, top / "probe",
                    "--release"], cwd=top / "compiler", check=True, timeout=180)
    return top / "probe/naxus"


def compare(sdk, top, binary):
    def observe(project, *args, mismatch=False):
        p = subprocess.run([binary, *map(str, args)], cwd=project, text=True, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, env=dict(os.environ, NAXUS_SDK=str(sdk)), timeout=60)
        assert p.returncode == int(mismatch), p
        if mismatch:
            assert "NX2613 public definition mismatch" in p.stdout, p
        lines = p.stdout.splitlines()
        return [tuple(lines[i + 1:i + 10]) for i, s in enumerate(lines) if s == "item"]

    def consumer(app, text):
        main = app / "src/main.nx"
        for args in [("check",), ("editor", main, "diagnostics", 0),
                     ("editor", main, "inspect", text.index("make") + 1)]:
            yield observe(app, *args)

    for direct in (True, False):
        lib, app, _ = fixtures["fixture"](top / str(direct), direct)
        wanted = [("/Reader", name, "8", "15", "15", "8", "8", "8", "8") for name in ("build", "make")]
        assert observe(lib, "check") == wanted
        assert observe(lib, "build") == wanted
        for items in consumer(app, fixtures["APP"]):
            assert items == wanted, items

    for source in (True, False):
        root = top / f"routes-{source}"
        lib, app, api = fixtures["routes"](root / "ws", source)
        expected = observe(lib, "build")
        assert len(expected) == 8 and observe(lib, "check") == expected, expected
        for path, mask in [("/Reader", "10"), ("/catalog/Reader", "8")]:
            target = [(path, name, "0", mask, "15", mask, mask, limit, mask)
                      for name, limit in [("build", "10"), ("make", "10"), ("read", "10"), ("read", "15")]]
            assert [item for item in expected if item[0] == path] == target, expected
        for items in consumer(app, fixtures["APP"]):
            assert items == expected, (expected, items)
        store = root / "store"
        if source:
            fixtures["mirror"](lib, api, store)
        else:
            write(store / ".naxus-registry", "availability-test")
            (store / "tickets").mkdir()
            run(sdk, lib, *approve(lib, store))
        for route in ("tickets", "tickets/catalog"):
            project = root / route
            text = fixtures["APP"].replace("'tickets'", f"'{route}'")
            fixtures["client"](project, "1", text)
            run(sdk, project, "install", "--from" if source else "--registry", store)
            for items in consumer(project, text):
                # Source verification covers the whole interface. Native
                # only decodes the section selected by the current import.
                if source:
                    assert items == expected, (items, expected)
                else:
                    key = route[len("tickets"):] + "/Reader"
                    assert items == [r for r in expected if r[0] == key], (items, expected)
        if source:
            mutation = root / "mutation"
            fixtures["client"](mutation, "1")
            run(sdk, mutation, "install", "--from", store)
            wrong = observe(mutation, "check", mismatch=True)
            assert len(wrong) == 8 and all(r[-2] == "15" for r in wrong), wrong
        print("pre-output comparison", "source" if source else "native", expected)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    sdk = Path(sys.argv[1]).resolve()
    with TemporaryDirectory() as folder:
        top = Path(folder).resolve()
        probe = compiler(sdk, top / "trace")
        compare(sdk, top, probe)
        signal.alarm(180)
        public_references.verify(sdk, top / "references", probe)
