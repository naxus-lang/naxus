"""Verify selected package units, the recorded closure and executable reuse."""
import os
from pathlib import Path
from publication_fixture import approve
import runpy
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
fixtures = runpy.run_path(str(HERE / "test-resolved-dependencies.py"))
SDK, run, project, library = (fixtures[k] for k in ("SDK", "run", "project", "library"))


def inputs(result):
    lines = [row.split("\t") for row in result.stderr.splitlines() if row.startswith("link\t")]
    assert len(lines) == 1, result
    row = lines[0]
    start = next(i for i, arg in enumerate(row) if arg.endswith("/main.o"))
    return row[start + 1:row.index("-o")]


def compare(app, flags, expected, answer, sdk=SDK):
    dest = app / "direct"
    if dest.exists():
        shutil.rmtree(dest)
    direct = run(app, "build", app / "src/main.nx", sdk, dest, *flags, compiler=True, sdk=sdk)
    product = run(app, "run", *flags, sdk=sdk)
    args = inputs(direct)
    assert args == inputs(product), (args, inputs(product))
    selected = [s.split("/.naxus/packages/")[1].split("/1.0.0/")[0]
                for s in args if s.endswith(".nxi.o")]
    assert selected == expected, (selected, expected, args)
    assert subprocess.check_output([dest / "naxus"], text=True) == product.stdout == f"{answer}\n", product
    return args


def cache(sdk, app, profile, flags):
    env = dict(os.environ, NAXUS_SDK=str(sdk))
    env.pop("NAXUS_BOOTSTRAP_TRACE", None)
    exe = app / "out" / profile / "demo"

    def build():
        return subprocess.check_output([sdk / "bin/naxus", "build", *flags, "--explain-cache"],
                                       cwd=app, text=True, env=env, timeout=60)

    def reuse(hit):
        prior = exe.stat().st_ino
        report = build()
        assert "IR cache hit" in report, report
        assert ("executable cache hit" if hit else "executable cache miss") in report, report
        assert (exe.stat().st_ino == prior) == hit, report
        assert subprocess.check_output([exe], text=True) == "42\n"

    assert "executable cache miss" in build()
    if not (app / ".naxus/cache/self" / ("native-" + profile)).exists():
        assert "--require-cache" not in sys.argv, "host toolchain disables executable reuse"
        reuse(False)
        print(profile, "host toolchain disables executable reuse")
        return
    reuse(True)
    # Tracing would disable executable reuse. Exercise the real hit path:
    # a cached program is never authority to skip full dependency checks.
    record = app / ".naxus/cache/self" / ("native-" + profile)
    lock = app / "naxus.lock"
    saved = exe.stat().st_ino, exe.read_bytes(), record.read_bytes(), lock.read_bytes()
    for name in ("@team/leaf", "leaf"):
        obj = app / ".naxus/packages" / name / "1.0.0/leaf.nxi.o"
        held = obj.rename(obj.with_suffix(".held"))
        try:
            failed = subprocess.run([sdk / "bin/naxus", "build", *flags, "--explain-cache"],
                                    cwd=app, text=True, env=env, timeout=60, capture_output=True)
            assert failed.returncode == 1 and "NX2613" in failed.stdout + failed.stderr, failed
            assert "executable cache hit" not in failed.stdout, failed
            assert saved == (exe.stat().st_ino, exe.read_bytes(), record.read_bytes(), lock.read_bytes())
        finally:
            held.rename(obj)
        reuse(True)
    print(profile, "warm cache rejected missing unused and used dependencies, prior result reusable after recovery")
    suffix, other = ("_debug.a", ".a") if not flags else (".a", "_debug.a")
    for group, hit in (("tasks", True), ("core", False)):
        archive = sdk / "lib" / ("libnaxus_" + group + suffix)
        original = archive.read_bytes()
        alternative = archive.with_name("libnaxus_" + group + other).read_bytes()
        assert original != alternative
        archive.write_bytes(alternative)
        reuse(hit)
        reuse(True)
        archive.write_bytes(original)
        reuse(hit)
    print(profile, "unselected tasks hit, selected core relink, repeat hit, restored core relink")


def shared_desktop(product):
    # The previous document editor also leaked into the city executable
    # through desktop.o even when the document ABI itself was unreachable.
    names = subprocess.check_output(["/usr/bin/nm", "-j", product], text=True)
    for old in ("nx_desktop_document_", "nxNewDocumentEditor", "nxFileRowPixels",
                "NXDocumentInput", "NXDocumentWindow", "NXDocumentBrowser",
                "NXTextDocument", "NXEditorPane", "NXFileRows", "NXFileList"):
        assert old not in names, (product, old)
    for shared in ("_ui_run", "_OBJC_CLASS_$_NXMultilineInput", "_OBJC_CLASS_$_NXTextArea"):
        assert shared in names.splitlines(), (product, shared)
    if product.suffix == ".a":
        members = subprocess.check_output(["/usr/bin/ar", "-t", product], text=True).splitlines()
        assert "desktop.o" in members and not any(m.startswith("document_") for m in members), members


def desktop(root, profile, flags, sdk):
    for name in ("store", "store-desktop"):
        shutil.copytree(HERE.parents[1] / "examples" / name, root / name,
                        ignore=shutil.ignore_patterns(".naxus", "out"))
    demo = root / "store-desktop"
    suffix = ".a" if flags else "_debug.a"
    archive = sdk / "lib" / ("libnaxus_desktop" + suffix)
    exe = demo / "out" / profile / "store-search"
    # The workspace SDK ships the private AppKit adapter. The preview
    # candidate omits it. Both paths must reject an absent implementation.
    prior = None
    if archive.exists():
        direct = run(demo, "build", demo / "main.nx", sdk, root / "ui", *flags, compiler=True, sdk=sdk)
        built = run(demo, "build", *flags, sdk=sdk)
        core = sdk / "lib" / ("libnaxus_core" + suffix)
        assert inputs(direct) == inputs(built) == [str(core), str(archive)]
        shared_desktop(archive)
        shared_desktop(exe)
        assert (root / "ui/main.ll").read_text().count("call i32 @ui_run(ptr @desktop_event)") == 1
        prior = exe.read_bytes()
        assert prior == (root / "ui/naxus").read_bytes()
        print(profile, "desktop direct and project inputs and binaries match")
        archive.rename(archive.with_suffix(".saved"))
    else:
        assert "--require-desktop" not in sys.argv
        assert not list((sdk / "lib").glob("libnaxus_desktop*.a"))
    for cmd in (("build",), ("build", demo / "main.nx", sdk, root / "missing")):
        failed = run(demo, *cmd, *flags, compiler=len(cmd) > 1, sdk=sdk, error="missing native input")
        assert str(archive) in failed.stdout and "link\t" not in failed.stderr, failed
        assert (exe.read_bytes() if exe.exists() else None) == prior
        assert not (root / "missing/naxus").exists()
    if prior is not None:
        archive.with_suffix(".saved").rename(archive)
    print(profile, "missing desktop input rejected on both paths")


def exercise(root, profile, flags, sdk):
    mirror = root / "mirror"
    mirror.mkdir(parents=True)
    (mirror / ".naxus-registry").write_text("example\n")
    leaf = library(root, mirror, "leaf", "return 20;", flags)
    # Same leaf implementation in two scopes. The unused first entry must
    # not be selected by its content digest when the second one is used.
    shutil.copytree(leaf, mirror / "@team/leaf/1.0.0")
    deps = '[dependencies]\n"@team/leaf"="1"\nleaf="1"\n'
    author = project(root / "author", "bridge", deps)
    run(author, "install", "--registry", mirror)
    entry = author / "src/main.nx"
    entry.write_text("import { Module } from '@naxus/app'; import { Bridge } from './bridge.nx'; "
                     "@Module({ exports: [Bridge] }) class Library {}")
    api = author / "out" / profile / "bridge.nxi.inputs"
    for expression, kind in [("21", "check"), ("this.item.value() + 1", "link")]:
        (author / "src/bridge.nx").write_text(
            "import { Leaf as Other } from '@team/leaf'; import { Leaf } from 'leaf'; "
            "class Bridge { constructor(private other: Other, private item: Leaf) {} "
            "value(): int { if (false) { return this.other.value(); } return " + expression + "; } }")
        run(author, "build", *flags, compiler=True)
        record = api.read_bytes()
        run(author, "build", *flags)
        assert api.read_bytes() == record
        assert record.count(b"dependency check @team/leaf ") == 1, record
        assert record.count(f"dependency {kind} leaf ".encode()) == 1, record
    # The explicit application entry does not convert a module to an executable.
    bad = run(author, "build", entry, SDK, root / "invalid", *flags, compiler=True,
              error="module has no application entry")
    assert "link\t" not in bad.stderr and not (root / "invalid").exists()
    (mirror / "bridge").mkdir()
    run(author, *approve(author, mirror))
    library(root, mirror, "right", "", flags)
    app = project(root / "app", "demo", deps + 'bridge="1"\nright="1"\n')
    run(app, "install", "--registry", mirror)
    main = app / "src/main.nx"
    prefix = ("import { Leaf as Other } from '@team/leaf'; import { Leaf } from 'leaf'; "
              "import { Bridge } from 'bridge'; import { Right } from 'right'; "
              "class App { constructor(private other: Other, private leaf: Leaf, "
              "private a: Bridge, private b: Right) {} "
              "dead(): int { return this.other.value(); } run() { "
              "if (false) { console.log(this.leaf.value()); } console.log(")
    for expression, expected, answer in [
        ("42", [], 42),
        ("this.leaf.value()", ["leaf"], 20),
        ("this.other.value()", ["@team/leaf"], 20),
        ("this.leaf.value() + this.other.value()", ["leaf"], 40),
        ("this.a.value() + this.b.value() + this.leaf.value()", ["bridge", "right", "leaf"], 62),
        ("this.a.value() + this.b.value()", ["bridge", "right", "leaf"], 42),
    ]:
        main.write_text(prefix + expression + "); return 0.0; } }")
        compare(app, flags, expected, answer)
    print(profile, "module check/link, dead calls, scopes and shared direct/transitive unit OK")
    cache(sdk, app, profile, flags)
    exe = app / "out" / profile / "demo"
    prior = exe.read_bytes()
    for name in ("@team/leaf", "leaf"):
        obj = app / ".naxus/packages" / name / "1.0.0/leaf.nxi.o"
        saved = obj.rename(obj.with_suffix(".saved"))
        for cmd in (("check",), ("build", *flags)):
            failed = run(app, *cmd, error="NX2613")
            assert "link\t" not in failed.stderr and exe.read_bytes() == prior
        saved.rename(obj)
    compare(app, flags, ["bridge", "right", "leaf"], 42)
    print(profile, "missing unused and used objects rejected before linking, recovery OK")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        sdk = root / "sdk"
        shutil.copytree(SDK, sdk)
        for profile, flags in (("debug", ()), ("release", ("--release",))):
            exercise(root / profile, profile, flags, sdk)
            desktop(root / profile, profile, flags, sdk)
