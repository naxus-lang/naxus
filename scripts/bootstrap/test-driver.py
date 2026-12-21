"""Check the public development CLI without modifying the installed SDK."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]


def check_editor(sdk, tmp):
    folder = tmp / "editor"
    folder.mkdir()
    main = folder / "main.nx"
    target = folder / "item.nx"
    target.write_text('class Item { text(): string { return "ok"; } }')
    text = ("import { Item } from './item.nx';\n"
            "class App { constructor(private item: Item) {}\n"
            'run() { let name = "𠮷"; return this.item.text(); } }')
    main.write_text(text)
    overlay = folder / "overlay"
    overlay.write_text("\n" + target.read_text())
    env = os.environ.copy()
    env.pop("NAXUS_SDK", None)
    for mode, pos in (("inspect", text.index("text") + 1), ("complete", text.index("text")),
                      ("call", text.index("text(") + 5), ("diagnostics", 0)):
        outputs = []
        for binary in ("naxus", "naxus-editor"):
            run = subprocess.run([sdk / "bin" / binary, "editor", main, mode, str(pos), target, overlay],
                                 env=env, cwd=folder, capture_output=True, timeout=20)
            outputs.append((run.returncode, run.stdout, run.stderr))
        assert outputs[0] == outputs[1], (mode, outputs)
        if mode == "inspect":
            assert outputs[0][0] == 0 and str(target).encode() in outputs[0][1], outputs
    assert main.read_text() == text
    print("CLI and one-shot editor responses match with Unicode offsets and a dirty dependency")


def check_archives(sdk, tmp):
    slots = tmp / "thread-slots"
    subprocess.run(["/usr/bin/clang", "-std=c11", "-pthread", "-Wall", "-Wextra", "-Werror",
                    "-I", sdk / "runtime", Path(__file__).with_name("test-thread-slot.c"),
                    "-o", slots], check=True)
    subprocess.run([slots], timeout=10, check=True)
    source_sdk = tmp / "source-sdk"
    (source_sdk / "lib").mkdir(parents=True)
    for name in ("runtime", "packages", "lib/libnaxus_llvm.dylib"):
        (source_sdk / name).symlink_to(sdk / name)

    for example in ("async", "reactive-window"):
        source = ROOT / "examples" / example / "main.nx"
        expected = None
        for release in (False, True):
            dest = tmp / (example + ("-release" if release else "-debug"))
            args = [sdk / "bin/naxus", "build", source, sdk, dest]
            if release:
                args.append("--release")
            run = subprocess.run(args, check=True, text=True, capture_output=True, timeout=60,
                                 env={**os.environ, "NAXUS_BOOTSTRAP_TRACE": "1"})
            link = next(row.split("\t") for row in run.stderr.splitlines() if row.startswith("link\t"))
            suffix = ".a" if release else "_debug.a"
            for group in ("core", "tasks"):
                assert str(sdk / "lib" / ("libnaxus_" + group + suffix)) in link, link
            assert not any(arg.endswith((".c", ".S")) for arg in link), link
            out = subprocess.check_output([dest / "naxus"], timeout=10)
            assert out and (expected is None or expected == out), (example, out, expected)
            expected = out
            fallback = dest.with_name(dest.name + "-source")
            subprocess.run([*args[:3], source_sdk, fallback, *args[5:]], check=True, timeout=60)
            assert subprocess.check_output([fallback / "naxus"], timeout=10) == out
    # I/O uses the host archive, without pulling the compiler or task runtime
    # into the application. Compare file contents with a source-only SDK.
    packet = bytes(range(256)) * 23
    for release in (False, True):
        for root in (sdk, source_sdk):
            dest = tmp / f"io-{root.name}-{release}"
            args = [sdk / "bin/naxus", "build", ROOT / "examples/io/main.nx", root, dest]
            if release:
                args.append("--release")
            run = subprocess.run(args, check=True, text=True, capture_output=True, timeout=60,
                                 env={**os.environ, "NAXUS_BOOTSTRAP_TRACE": "1"})
            link = next(row.split("\t") for row in run.stderr.splitlines() if row.startswith("link\t"))
            suffix = ".a" if release else "_debug.a"
            assert ("-liconv" in link and
                    (str(root / "lib" / ("libnaxus_host" + suffix)) in link) == (root == sdk)), link
            assert any(arg.endswith("/naxus_io.c") for arg in link) == (root == source_sdk), link
            symbols = subprocess.check_output(["/usr/bin/nm", dest / "naxus"])
            assert b"_nx_bootstrap_" not in symbols and b"_nx_tasks_" not in symbols
            (dest / "packet.bin").write_bytes(packet)
            subprocess.run([dest / "naxus"], cwd=dest, timeout=10, check=True)
            assert (dest / "copy.bin").read_bytes() == packet
    print("Debug and Release host and task archives matched source-only builds")


def check(sdk, tmp):
    exe = sdk / "bin/naxus"
    env = {**os.environ, "HOME": str(tmp), "TMPDIR": str(tmp)}
    env.pop("NAXUS_SDK", None)
    check_editor(sdk, tmp)
    check_archives(sdk, tmp)
    project = tmp / "demo"

    def call(*args, cwd=project, success=True):
        p = subprocess.run([exe, *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=120)
        assert p.returncode >= 0 and (p.returncode == 0) == success, (args, p.returncode, p.stdout, p.stderr)
        return p.stdout

    assert "self-hosted" in call("--version", cwd=tmp)
    call("doctor", cwd=tmp)
    call("new", "demo", cwd=tmp)
    call("new", "demo", cwd=tmp, success=False)
    call("new", "server", "--template", "http", cwd=tmp)
    call("build", cwd=tmp / "server")
    call("check")
    main = project / "src/main.nx"
    dep = main.with_name("greeting-service.nx")
    test = dep.with_name("greeting-service.test.nx")
    before = dep.read_text()
    assert "ctor → GreetingService" in call("graph", main)
    assert "IR cache miss" in call("build", "--timings")
    assert "IR cache hit" in call("run", "--timings", "--", "空 白", "x;y")
    assert "Hello, Naxus!" in call("run", "--release")
    dep.write_text(before.replace("Naxus!", "SDK!"))
    assert "IR cache miss" in call("build", "--timings")
    assert "Hello, SDK!" in call("run")
    binary = project / "out/debug/demo"
    stamp = binary.with_name(".demo.naxus-sha256")
    previous = binary.read_bytes()
    assert stamp.read_text() == sha256(previous).hexdigest()
    dep.write_text("class GreetingService { text() { return missing; } }")
    call("build", success=False)
    dep.write_text(before)
    bad = tmp / "invalid.o"
    bad.write_text("bad object")
    call("build", "--link", bad, success=False)
    assert binary.read_bytes() == previous
    assert stamp.read_text() == sha256(previous).hexdigest()
    assert "Hello, Naxus!" in call("run")
    rows = json.loads(call("test", "--all", "--jobs", "2", "--json", "--coverage"))
    assert len(rows) == 2 and all(r["status"] == "passed" for r in rows), rows
    assert "GreetingService.text" in (project / ".naxus/coverage/methods.txt").read_text()
    assert ET.fromstring(call("spec", "--list", "--junit")).attrib["tests"] == "1"
    assert json.loads(call("test", "--list", "--json", "absent")) == []
    orig = test.read_text()
    test.write_text(orig.replace("Hello, Naxus!", "incorrect"))
    assert json.loads(call("test", "--json", success=False))[0]["status"] == "failed"
    test.write_text(orig)
    call("test", "--jobs", "0", success=False)
    call("test", "--json", "--junit", success=False)
    binary.write_bytes(b"user data")
    call("clean", success=False)
    call("build", success=False)
    assert binary.read_bytes() == b"user data"
    binary.unlink()
    stamp.unlink()
    call("clean")
    assert not (project / "out/release/demo").exists()
    target = tmp / "outsider"
    target.mkdir()
    (project / "out/debug").rmdir()
    (project / "out/debug").symlink_to(target, target_is_directory=True)
    call("build", success=False)
    assert not list(target.iterdir())
    (project / "out/debug").unlink()
    manifest = project / "naxus.toml"
    text = manifest.read_text()
    manifest.write_text(text + '\n[build]\noutput = "../outsider"\n')
    call("build", success=False)
    assert not list(target.iterdir())
    base = "name='demo'\nversion='1'\n"
    for invalid in ("[project]", "[build.test]\noptimization=2", "[build]\noptimization=4",
                    "[build]\noutput='.naxus'", "[paths]\n'@naxus'='src'",
                    "[paths]\nfoo='src'\n[dependencies]\nfoo='1'",
                    "[dependencies]\nfoo='../src'", "[dependencies]\n'@naxus/http'='1'",
                    "[dependencies]\nfoo='1'\n[dev-dependencies]\nfoo='2'"):
        manifest.write_text(base + invalid)
        call("check", success=False)
    manifest.write_text(base + "[build]\noptimization=1\n[dependencies]\n'@owner/pkg'='1'")
    call("check")
    artifact = tmp / "cache.ll"
    invocation = ("compile", main, "--incremental", "--timings", "-o", artifact)
    assert "timing emit " not in call(*invocation)
    inode, saved = artifact.stat().st_ino, artifact.read_bytes()
    hit = call(*invocation)
    assert "cache hit" in hit and "timing emit " not in hit
    assert artifact.stat().st_ino == inode
    artifact.write_bytes(b"x" * len(saved))
    assert "cache hit" in call(*invocation) and artifact.read_bytes() == saved
    alias = tmp / "alias.ll"
    alias.symlink_to(dep)
    call("compile", main, "-o", alias, success=False)
    assert dep.read_text() == before and alias.is_symlink()
    manifest.write_text(text + '\n[build.release]\noutput = "custom"\noptimization = 1\n')
    main.write_text(main.read_text().replace("./greeting-service.nx", "@app/greeting-service"))
    call("build", "--release")
    assert (project / "custom/release/demo").is_file()
    call("clean")
    assert not (project / "custom/release/demo").exists()
    print("projects, output protection, aliases, profiles, cache, test, spec and coverage passed", flush=True)

    source = ROOT / "examples/layout/main.nx"
    layout = call("layout", source)
    assert "Row size=48 align=16 stride=48" in layout and "position @ 16" in layout
    serial = tmp / "serial.ll"
    parallel = tmp / "parallel.ll"
    assert "timing " not in call("compile", source, "-o", serial)
    timed = tmp / "timed.ll"
    report = call("compile", source, "--timings", "-o", timed)
    phases = [line.split() for line in report.splitlines() if line.startswith("timing ")]
    assert [row[1] for row in phases] == ["load", "check", "emit"], report
    assert all(len(row) == 4 and row[2] == "ns" and row[3].isdigit() for row in phases), report
    assert timed.read_bytes() == serial.read_bytes()
    call("compile", source, "--parse-jobs", "4", "-o", parallel)
    assert serial.read_bytes() == parallel.read_bytes()
    call("compile", source, "--parse-jobs", "0", "-o", parallel, success=False)
    call("compile", source, "--incremental", "--emit-units", "2", "-o", parallel, success=False)
    main.write_text("""import { GreetingService } from './greeting-service.nx';
class App {
  constructor(private greeting: GreetingService) {}
  run() { if (this.greeting.text() != "Hello, Naxus!") { return 1.0; } return 0.0; }
}""")
    dest = tmp / "units"
    for policy in ("hash", "di", "calls"):
        call("compile", main, "--emit-units", "3", "--partition", policy, "--parse-jobs", "2", "-o", dest)
        units = sorted(dest.glob("unit*.ll"))
        assert len(units) == 3
        assert (dest / ".naxus-units").read_text().splitlines()[1:] == [sha256(f.read_bytes()).hexdigest() for f in units]
        program = tmp / "program"
        subprocess.run(["/usr/bin/clang", "-Wno-override-module", *units, sdk / "runtime/naxus_rt.c",
                        "-o", program], check=True)
        subprocess.run([program], check=True, timeout=10)
    extra = dest / "unit42.ll"
    extra.write_text("unrelated")
    call("compile", main, "--emit-units", "2", "-o", dest)
    assert not units[2].exists() and extra.read_text() == "unrelated"
    units[2].write_text("private")
    call("compile", main, "--emit-units", "3", "-o", dest, success=False)
    assert units[2].read_text() == "private" and extra.read_text() == "unrelated"
    units[2].unlink()
    units[1].write_text("edited")
    call("compile", main, "--emit-units", "4", "-o", dest, success=False)
    assert units[1].read_text() == "edited"
    main.write_text("class App { run() { return 7.0; } }")
    harness = tmp / "host.c"
    harness.write_text("int naxus_run(double*);int main(void){double x=0;return naxus_run(0)!=-1||naxus_run(&x)||x!=7;}")
    for mode in ("host", "baremetal"):
        call("compile", main, "--entry", mode, "--runtime", "none", "--no-extern", "-o", serial)
        subprocess.run(["/usr/bin/clang", "-Wno-override-module", serial, harness, "-o", program], check=True)
        subprocess.run([program], check=True, timeout=10)
    assert not list(tmp.rglob(".naxus-stage-*"))
    print("layout, parallel parsing, split IR, linking, ownership and host/baremetal C calls passed")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="naxus-cli-") as folder:
        check(Path(sys.argv[1]).resolve(), Path(folder).resolve())
