"""Rebuild a new compiler using only the previous self-hosted binary and SDK inputs."""
import argparse
from hashlib import sha256
import json
import runpy
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
PREVIOUS = "8ce4ef1"
PRODUCTS = ("main.ll", "main.o", "naxus")


def digest(file):
    return sha256(file.read_bytes()).hexdigest()


def bridge(path):
    # The previous stage cannot call either of the new host functions yet.
    # Teach it only their typed signatures. No new native calls in this step.
    syntax = path / "semantic/body/method-body.nx"
    emitter = path / "codegen/llvm/body-emitter.nx"
    anchor = '      if (text == "nx_bootstrap_link")'
    signatures = (
        '      if (text == "nx_bootstrap_info") { return this.external(index, "string/string/string", "string", out); }\n'
        '      if (text == "nx_bootstrap_fs") { return this.external(index, "string/string/string/int", "int", out); }\n'
    )
    original = syntax.read_text()
    assert original.count(anchor) == 1
    syntax.write_text(original.replace(anchor, signatures + anchor))
    marker = 'declare i64 @nx_bootstrap_link(ptr, ptr, i64, ptr) '
    original = emitter.read_text()
    assert original.count(marker) == 1
    emitter.write_text(original.replace(
        marker, marker + 'declare ptr @nx_bootstrap_info(ptr, ptr, ptr) declare i64 @nx_bootstrap_fs(ptr, ptr, ptr, i64) '))


def rebuild(work, seed, args, old, expected):
    # Match the last bridge-capable snapshot against its own evidence, then
    # use only its verified executable and the current isolated inputs.
    revision = runpy.run_path(str(Path(__file__).with_name("seed.py")))["STANDARD"]
    prior = work / "previous-source"
    prior.mkdir()
    archive = subprocess.check_output(["git", "archive", revision, "compiler/src", "tooling/src"], cwd=ROOT.parent)
    subprocess.run(["/usr/bin/tar", "-xf", "-"], cwd=prior, input=archive, check=True)
    for source, target in (("compiler/src", "naxus-compiler/src"), ("tooling/src", "tooling/src")):
        base = prior / source
        inputs = {str(Path(target) / p.relative_to(base)): digest(p) for p in base.rglob("*.nx")}
        assert inputs and inputs == {k: v for k, v in old["input"].items()
                                     if k.startswith(target + "/") and k.endswith(".nx")}
    for folder in ("SDK 日本", "naxus-compiler", "tooling"):
        shutil.copytree(args.current / folder, work / folder)
    shutil.copy2(args.current / "naxus.workspace.toml", work / "naxus.workspace.toml")
    for name, value in expected["input"].items():
        if name.startswith(("SDK 日本/", "naxus-compiler/", "tooling/", "naxus.workspace.toml")):
            assert digest(work / name) == value
    env = {"PATH": "/usr/bin:/bin", "HOME": str(work), "TMPDIR": str(work), "LC_ALL": "C"}
    entry = work / "naxus-compiler/src/main.nx"
    for compiler, dest in ((seed, "current"), (work / "current/naxus", "rebuilt")):
        subprocess.run(["/usr/bin/sandbox-exec", "-p", expected["profile"], compiler, "build", entry,
                        work / "SDK 日本", work / dest], cwd=work, env=env, check=True, timeout=480)
    actual = {name: digest(work / "rebuilt" / name) for name in PRODUCTS}
    assert actual == expected["products"]["debug-2"] == expected["products"]["debug-3"], actual
    print(revision, "release-3 -> current -> rebuilt Debug matched all three products", actual)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("previous", type=Path, help="previous test-stages.py evidence directory")
    parser.add_argument("current", type=Path, help="current test-stages.py evidence directory")
    args = parser.parse_args()
    old = json.loads((args.previous / "report.json").read_text())
    expected = json.loads((args.current / "report.json").read_text())
    with TemporaryDirectory(prefix="naxus-predecessor-") as d:
        work = Path(d).resolve()
        seed = work / "previous"
        shutil.copy2(args.previous / "release-3/naxus", seed)
        assert digest(seed) == old["products"]["release-3"]["naxus"] == old["products"]["release-2"]["naxus"]
        if "standard" in expected.get("origin", {}):
            return rebuild(work, seed, args, old, expected)
        # Reproduce the historical pre-workspace pair with its original ABI.
        previous = work / "previous-source"
        previous.mkdir()
        archive = subprocess.check_output(["git", "archive", PREVIOUS, "naxus-compiler/src"], cwd=ROOT.parent)
        subprocess.run(["/usr/bin/tar", "-xf", "-"], cwd=previous, input=archive, check=True)
        src = previous / "naxus-compiler/src"
        # Verify every file against the previous stage's actual inputs.
        prior = {k: v for k, v in old["input"].items() if k.startswith("naxus-compiler/src/")}
        assert {str(p.relative_to(previous)): digest(p) for p in src.rglob("*.nx")} == prior
        bridge(src)
        for folder in ("SDK 日本", "naxus-compiler/src"):
            shutil.copytree(args.current / folder, work / folder)
        for name, value in expected["input"].items():
            if name.startswith(("SDK 日本/", "naxus-compiler/src/")):
                assert digest(work / name) == value
        profile = expected["profile"]
        env = {"PATH": "/usr/bin:/bin", "HOME": str(work), "TMPDIR": str(work), "LC_ALL": "C"}
        # The bridge still emits the previous version's IR. Use the resulting
        # current compiler once to apply its own code generation changes.
        entrypoint = work / "naxus-compiler/src/main.nx"
        for compiler, entry, dest in [(seed, src / "main.nx", "bridge"),
                                      (work / "bridge/naxus", entrypoint, "current"),
                                      (work / "current/naxus", entrypoint, "rebuilt")]:
            subprocess.run(["/usr/bin/sandbox-exec", "-p", profile, compiler, "build", entry,
                            work / "SDK 日本", work / dest], cwd=work, env=env, check=True, timeout=480)
        actual = {name: digest(work / "rebuilt" / name) for name in PRODUCTS}
        assert actual == expected["products"]["debug-2"] == expected["products"]["debug-3"], actual
        print("previous release-3 -> ABI bridge -> current -> rebuilt Debug matched all three products", actual)


if __name__ == "__main__":
    main()
