"""Exercise the same public APIs from an ordinary program and the installed CLI."""
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from tooling_boundaries import uses_host_type


PROGRAM = """import { Process } from '@naxus/process/process';
import { Environment } from '@naxus/process/environment';
import { ChildProcess } from '@naxus/process/child-process';
import { FileInfo } from '@naxus/io/file-info';
import { FileEntries } from '@naxus/io/file-entries';
import { TemporaryDirectory } from '@naxus/io/temporary-directory';
import { LineEnding } from '@naxus/io/line-ending';
class App {
  constructor(private process: Process, private env: Environment, private child: ChildProcess, private info: FileInfo,
              private entries: FileEntries, private temp: TemporaryDirectory, private ending: LineEnding) {}
  run() {
    let args = this.process.args();
    let file = args[1];
    let dir = args[2];
    if (args[0] == "entries") {
      if (this.info.isMissing(file)) { console.log("absent"); }
      if (this.entries.checkTree(dir, file)) { console.log("checked"); }
      if (this.entries.createTree(dir, file)) { console.log("created"); }
      return 0.0;
    }
    if (args[0] == "scratch") {
      let scratch = this.temp.create(dir, file);
      if (scratch == "") { return 1.0; }
      if (this.entries.createTree(scratch, "one/two") == false) { return 1.0; }
      console.log(scratch);
      return 0.0;
    }
    if (args[0] == "protect") { return double(this.entries.removeWrite(file)); }
    if (args[0] == "move") { return double(this.entries.move(file, dir)); }
    if (args[0] == "exchange") { return double(this.entries.exchange(file, dir)); }
    if (args[0] == "command") {
      let command = new List<string> {};
      for (let i = 2; i < args.length(); i = i + 1) { command.add(args[i]); }
      return double(this.child.command(command, file));
    }
    if (args[0] == "crlf") { console.log(this.ending.crlf().length()); return 0.0; }
    if (args[0] == "inspect") {
      if (this.info.isFile(file)) { console.log("file"); }
      if (this.info.pointsToFile(file)) { console.log("target"); }
      if (this.info.isDirectory(file)) { console.log("dir"); }
      return 0.0;
    }
    if (args[0] == "env") {
      console.log(this.env.executable());
      if (this.env.nonempty(file)) { console.log(this.env.value(file)); }
      return 0.0;
    }
    if (args[0] == "replace") { return double(this.child.replace(file, dir, 3)); }
    if (args[0] == "invalid") { return double(this.child.runForwarded(file, dir, 4)); }
    return double(this.child.runForwarded(file, dir, 3));
  }
}
"""


def check(sdk):
    with TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        bad = subprocess.run([sdk / "bin/naxus", "--version"], cwd=work, capture_output=True,
                             env=dict(os.environ, NAXUS_SDK=str(work / "absent")), timeout=10)
        assert bad.returncode == 1 and b"cannot locate SDK" in bad.stdout, bad
        root = work / "source"
        root.mkdir()
        for name in ("runtime", "packages"):
            (root / name).symlink_to(sdk / name)
        (root / "lib").mkdir()
        llvm = "libnaxus_llvm.dylib"
        (root / "lib" / llvm).symlink_to(sdk / "lib" / llvm)
        src = work / "main.nx"
        src.write_text(PROGRAM)
        sub = work / "日本 語"
        sub.mkdir()
        (work / "link").symlink_to(src)
        (work / "broken").symlink_to(work / "missing")
        (work / "folder").symlink_to(sub)
        for release in (False, True):
            for inputs in (root, sdk):
                dest = work / (inputs.name + str(release))
                result = subprocess.run(
                    [sdk / "bin/naxus-compiler", "build", src, inputs, dest, *(["--release"] if release else [])],
                    cwd=work, capture_output=True, text=True, timeout=60,
                    env=dict(os.environ, NAXUS_BOOTSTRAP_TRACE="1"))
                assert result.returncode == 0, result
                ir = (dest / "main.ll").read_text()
                assert "nx_bootstrap_" not in ir and "naxus_bootstrap" not in result.stderr
                for unit in ("child", "entries", "environment", "lines", "temporary"):
                    suffix = "" if release else "_debug"
                    arg = f"runtime/naxus_{unit}.c" if inputs == root else f"lib/libnaxus_{unit}{suffix}.a"
                    assert str(inputs / arg) in result.stderr, result.stderr
                exe = dest / "naxus"

                def call(*args, code=0):
                    run = subprocess.run([exe, *args], cwd=work, capture_output=True, text=True, timeout=10,
                                         env=dict(os.environ, CHECK_VALUE="日本 語", CHECK_EMPTY=""))
                    assert run.returncode == code, run
                    return run.stdout

                assert call("env", "CHECK_VALUE", "") == f"{exe}\n日本 語\n"
                assert call("env", "CHECK_EMPTY", "") == f"{exe}\n"
                for name, expected in (("main.nx", "file\ntarget\n"), ("link", "target\n"), ("broken", ""),
                                       ("missing", ""), ("folder", ""), (sub.name, "dir\n")):
                    assert call("inspect", name, "") == expected
                for action in ("run", "replace"):
                    assert call(action, "/bin/pwd", sub) == f"{sub}\n"
                    assert call(action, "/usr/bin/printf", "", "<%s>", "", "日 本", "a\nb") == "<><日 本><a\nb>"
                    call(action, "/usr/bin/false", "", code=1)
                    call(action, "/usr/bin/true", "missing", code=1)
                    call(action, "missing", sub, code=1)
                call("invalid", "/usr/bin/true", "", code=1)
                assert call("crlf", "", "") == "2\n"
                assert call("entries", "broken", work) == ""
                assert call("entries", "folder", work) == ""
                assert call("entries", "../" + work.name, work) == ""
                assert call("entries", "link", work) == ""
                assert call("entries", "new/../escape", work) == "absent\n"
                assert not (work / "new").exists()
                assert call("entries", dest.name + "/nested/ok", work) == "absent\nchecked\ncreated\n"
                scratch = Path(call("scratch", ".owned-", sub).strip())
                assert scratch.parent == sub and not scratch.exists()
                call("scratch", "bad/name", sub, code=1)
                out = dest / "output"
                call("command", out, "/usr/bin/printf", "%s", "日本 語")
                call("command", out, "/usr/bin/true", code=1)
                assert out.read_text() == "日本 語" and not out.stat().st_mode & 0o077
                for command in (["true"], ["/usr/bin/true", ""], ["/usr/bin/true", "a\nb"], ["/usr/bin/true"] + ["a"]*32):
                    call("command", "", *command, code=1)
                call("command", "", "/usr/bin/true", *(["a"]*31))
                other = dest / "other"
                os.link(out, other)
                call("protect", out, "", code=1)
                other.unlink()
                other.symlink_to(out)
                call("protect", other, "", code=1)
                other.unlink()
                call("protect", out, "")
                assert not out.stat().st_mode & 0o222
                call("move", out, other)
                out.write_bytes(b"a")
                call("move", out, other, code=1)
                call("exchange", out, other)
                assert other.read_bytes() == b"a" and out.read_text() == "日本 語"
    print("Child process, environment and file targets passed with source and archive SDKs")


def boundaries(root):
    for file in (*(root / "cli/src").rglob("*.nx"), *(root / "tools/pm/src").rglob("*.nx")):
        source = file.read_text()
        assert not uses_host_type(source) and "nx_bootstrap_" not in source, file
    for name in ("child", "environment", "entries", "temporary", "transfer", "lines"):
        source = (root / f"compiler/runtime/naxus_{name}.c").read_text()
        assert not re.search(r"NAXUS_SDK|NAXUS_REGISTRY|/v1/|naxus-(?:compiler|pm)|nx_bootstrap_|naxus_driver", source), name


def transfer(sdk, root, server):
    source = root / "main.nx"
    source.write_text("""import { FileTransfer } from '@naxus/io/file-transfer';
import { Process } from '@naxus/process/process';
class App {
  constructor(private transfer: FileTransfer, private process: Process) {}
  run() {
    let args = this.process.args();
    if (args[0] == "get") { return double(this.transfer.download(args[1], args[2], 8)); }
    return double(this.transfer.upload(args[1], args[2], 8, args[3], "test-only", true));
  }
}""")
    origin = f"http://127.0.0.1:{server.server_port}"
    for mode in ("debug", "release"):
        out = root / mode
        subprocess.run([sdk / "bin/naxus-compiler", "build", source, sdk, out,
                        *(["--release"] if mode == "release" else [])], check=True, timeout=60)
        assert "nx_bootstrap_" not in (out / "main.ll").read_text()

        def call(*args, code=0):
            run = subprocess.run([out / "naxus", *args], cwd=root, capture_output=True, timeout=10)
            assert run.returncode == code and b"test-only" not in run.stdout + run.stderr, run

        file = out / "data"
        server.data["/sample"] = b"123456789"
        call("get", origin + "/sample", file, code=1)
        assert not file.exists()
        server.data["/sample"] = b"12345678"
        call("get", origin + "/sample", file)
        call("get", origin + "/sample", file, code=1)
        assert file.read_bytes() == b"12345678"
        endpoint = "/v1/books/" + mode + "/files"
        call("put", origin + endpoint, file, origin + "0", code=1)
        assert endpoint not in server.data
        call("put", origin + endpoint, file, origin)
        assert server.data[endpoint] == file.read_bytes()
        call("put", origin + endpoint, file, origin, code=1)
    print("File transfer bounds, destination, origin and exclusive upload passed")
