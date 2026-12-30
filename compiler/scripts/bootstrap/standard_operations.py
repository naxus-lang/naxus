"""The toolchain's OS operations also work in a standalone program."""
from hashlib import sha256
import os
import re
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory

PROGRAM = """import { Process } from '@naxus/process/process';
import { Environment } from '@naxus/process/environment';
import { Interrupt } from '@naxus/process/interrupt';
import { Jobs } from '@naxus/process/jobs';
import { RecordPipes } from '@naxus/process/record-pipes';
import { CapturedLines } from '@naxus/process/captured-lines';
import { MonotonicClock } from '@naxus/process/monotonic-clock';
import { StandardStreams } from '@naxus/io/standard-streams';
import { LoopbackSocket } from '@naxus/io/loopback-socket';
import { FileMetadata } from '@naxus/io/file-metadata';
import { VerifiedFile } from '@naxus/io/verified-file';
import { Words } from '@naxus/io/words';
import { TextBatch } from '@naxus/io/text-batch';
import { TextScratch } from '@naxus/io/text-scratch';

class App {
  constructor(private process: Process, private env: Environment, private jobs: Jobs,
              private pipes: RecordPipes, private capture: CapturedLines, private clock: MonotonicClock,
              private streams: StandardStreams, private socket: LoopbackSocket, private interrupt: Interrupt,
              private files: FileMetadata, private verified: VerifiedFile, private scratch: TextScratch) {}

  run() {
    let args = this.process.args();
    let op = args[0];
    let file = args[1];
    let cmd = new List<string> {};
    for (let i = 1; i < args.length(); i = i + 1) { cmd.add(args[i]); }
    let data = this.jobs.arguments(cmd);
    if (op == "output") { console.log(this.jobs.output(data)); return 0.0; }
    if (op == "execute") { return double(this.jobs.execute(cmd, "")); }
    if (op == "capture") {
      if (this.capture.run(data) != 0) { return 1.0; }
      console.log(this.capture.line());
      console.log(this.capture.line());
      return 0.0;
    }
    if (op == "wait") {
      let job = this.jobs.start(data, "", "", "", 0);
      if (job == 0) { return 1.0; }
      if (this.jobs.wait(job, -2) != -1) { return 2.0; }
      if (this.jobs.wait(job, 1) != -2) { return 3.0; }
      if (this.jobs.poll(job) != -2) { return 4.0; }
      if (this.jobs.stop(job) < 128) { return 5.0; }
      if (this.jobs.poll(job) != -1) { return 6.0; }
      return 0.0;
    }
    if (op == "clock") {
      let start = this.clock.now();
      if (start < 0) { return 1.0; }
      if (this.clock.sleep(-1) != 1) { return 2.0; }
      if (this.clock.sleep(1) != 0) { return 3.0; }
      if (this.clock.now() <= start) { return 4.0; }
      if (this.env.defined("SAMPLE_EMPTY") != 1) { return 5.0; }
      if (this.env.prefix("SAMPLE_") != 1) { return 6.0; }
      if (this.env.machine() == "") { return 7.0; }
      if (this.env.release() == "") { return 8.0; }
      return 0.0;
    }
    if (op == "pipes") {
      if (this.interrupt.watch() != 0) { return 1.0; }
      if (this.pipes.poll(1, 0) != -2) { return 2.0; }
      if (this.pipes.open(1, data, 0, 1, 0) != 0) { return 3.0; }
      if (this.pipes.write(1, "日本 語") != 0) { return 4.0; }
      if (this.pipes.poll(1, 2000) != 2) { return 5.0; }
      console.log(this.pipes.message());
      return 0.0;
    }
    if (op == "listen") {
      console.log(this.socket.listen(0));
      if (this.streams.flush(1) != 0) { return 1.0; }
      for (let j = 0; j < 5; j = j + 1) {
        if (this.socket.receive(1000, "!") == 1) { return double(this.socket.send("reply=", this.socket.message())); }
      }
      return 2.0;
    }
    if (op == "input") {
      let line = this.streams.input(10, 4);
      if (this.streams.status() != 1) { return 1.0; }
      console.log(this.streams.size());
      return double(this.streams.write(line + this.streams.ascii(10), 1));
    }
    if (op == "text") {
      if (this.scratch.open() != 0) { return 1.0; }
      let words = new Words { first: 35 };
      if (words.clear() != 0) { return 2.0; }
      if (words.write(-1) != 1) { return 3.0; }
      if (words.append("H") != 0) { return 4.0; }
      if (words.write(1152921504606846975) != 0) { return 5.0; }
      let text = words.take();
      if (words.read(text, 1) != 1152921504606846975) { return 6.0; }
      if (words.read(text, 2) != -1) { return 7.0; }
      let batch = new TextBatch { workers: 2 };
      if (batch.open("=", "!") != 0) { return 8.0; }
      if (batch.group() != 0) { return 9.0; }
      if (batch.put("日本", "語", 1) != 0) { return 10.0; }
      if (batch.group() != 0) { return 11.0; }
      if (batch.put("a", "b", 0) != 0) { return 12.0; }
      if (batch.render() != 0) { return 13.0; }
      console.log(batch.next());
      console.log(batch.next());
      return double(batch.clear());
    }
    if (op == "metadata") {
      if (this.files.identity(file, 0) == "") { return 1.0; }
      if (this.files.readable(file) != 1) { return 2.0; }
      if (this.files.executable("/bin/cat") != 1) { return 3.0; }
      if (this.files.compare(file, "sample") != 0) { return 4.0; }
      console.log(this.verified.exact(file, 1));
      return 0.0;
    }
    if (op == "duplicate") { return double(this.files.link(file, args[2])); }
    if (op == "retain") { return double(this.files.dropLink(file, args[2])); }
    if (op == "matching") { return double(this.files.removeMatching(file, args[2])); }
    if (op == "empty") { return double(this.files.removeEmpty(file)); }
    if (op == "check") { return double(this.verified.check(file, file + ".hash")); }
    if (op == "remove") { return double(this.verified.remove(file, file + ".hash")); }
    console.log(this.verified.publish(file, file + ".hash", args[2], file + ".tmp", file + ".bak"));
    return 0.0;
  }
}
"""


def exercise(exe, work):
    def call(*args, code=0, data=b""):
        result = subprocess.run([exe, *args], cwd=work, capture_output=True, input=data, timeout=10,
                                env=dict(os.environ, SAMPLE_EMPTY=""))
        assert result.returncode == code, result
        return result.stdout.decode()

    call("clock", "")
    call("wait", "/bin/sleep", "5")
    call("execute", "/usr/bin/false", code=1)
    call("execute", "/usr/bin/true")
    call("execute", "true", code=1)
    assert call("output", "/usr/bin/printf", "<%s>", "", "日本 語", "a\nb") == "<><日本 語><a\nb>\n"
    assert call("capture", "/usr/bin/printf", "ab\ncd\n") == "ab\ncd\n"
    assert call("pipes", "/bin/cat") == "日本 語\n"
    assert call("input", "", data="日a\n".encode()) == "4\n日a\n"
    for bad in (b"", b"123", b"12345\n", b"\xff\n"):
        call("input", "", data=bad, code=1)
    assert call("text", "") == "日本=語!\nab\n"
    with subprocess.Popen([exe, "listen", ""], cwd=work, stdout=subprocess.PIPE) as proc:
        try:
            port = int(proc.stdout.readline())
            with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                sock.sendall(b"hello!")
                assert sock.makefile("rb").read() == b"reply=hello!"
            assert proc.wait(timeout=5) == 0
        finally:
            if proc.poll() is None:
                proc.kill()
    source = work / "入力 1"
    output = work / "file"
    receipt = work / "file.hash"
    call("check", output)
    for value in (b"sample", b"other"):
        source.write_bytes(value)
        digest = sha256(value).hexdigest() + "\n"
        if value == b"sample":
            assert call("metadata", source) == digest
        assert call("publish", output, source) == digest
        assert not source.exists() and receipt.read_text() == digest.strip()
        call("check", output)
    output.write_bytes(b"changed")
    call("check", output, code=1)
    call("remove", output, code=1)
    source.write_bytes(b"refuse")
    assert call("publish", output, source) == "\n"
    assert output.read_bytes() == b"changed" and not (work / "file.tmp").exists()
    output.write_bytes(b"other")
    call("remove", output)
    assert not output.exists() and not receipt.exists()
    folder = work / "子"
    folder.mkdir()
    link = folder / "link"
    call("duplicate", source, link)
    call("empty", folder, code=1)
    call("retain", link, output, code=1)
    call("retain", link, source)
    call("empty", folder)
    call("matching", source, "0" * 64, code=1)
    assert source.read_bytes() == b"refuse"
    call("matching", source, sha256(b"refuse").hexdigest())
    assert not source.exists()


def check(sdk):
    with TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        root = work / "source"
        (root / "lib").mkdir(parents=True)
        for name in ("packages", "runtime", "lib/libnaxus_llvm.dylib"):
            (root / name).symlink_to(sdk / name)
        source = work / "main.nx"
        source.write_text(PROGRAM)
        for inputs in (root, sdk):
            for mode in ("debug", "release"):
                out = work / (inputs.name + mode)
                result = subprocess.run(
                    [sdk / "bin/naxus-compiler", "build", source, inputs, out,
                     *(["--release"] if mode == "release" else [])], capture_output=True, cwd=work,
                    env=dict(os.environ, NAXUS_BOOTSTRAP_TRACE="1"), text=True, timeout=60)
                assert result.returncode == 0, result
                assert "nx_bootstrap_" not in (out / "main.ll").read_text()
                for unit in ("words", "batch", "scratch", "streams", "loopback", "pipes", "capture",
                             "interrupt", "clock", "jobs", "metadata", "verified"):
                    suffix = "" if mode == "release" else "_debug"
                    name = f"runtime/naxus_{unit}.c" if inputs == root else f"lib/libnaxus_{unit}{suffix}.a"
                    assert str(inputs / name) in result.stderr, result.stderr
                exercise(out / "naxus", work)
    print("Standard operations passed from a standalone program using source and archived runtime inputs")

def boundaries(root, sdk):
    prohibited = re.compile(r"\bnx_bootstrap_|\b(?:import|private)\b[^\n]*\bHost\b|bootstrap-ffi|native/host\.nx")
    for folder in ("compiler/src", "compiler/packages", "tooling/src", "cli/src", "tools/pm/src",
                   "tools/dev/src", "tools/debug/src"):
        for source in (root / folder).rglob("*.nx"):
            text = source.read_text()
            assert not prohibited.search(text), source
            if folder != "compiler/src":
                assert "nx_llvm_" not in text, source
    for example in ("import { Host } from 'tooling';", "constructor(private host: Host)",
                    "nx_bootstrap_info(", "import { f } from './native/bootstrap-ffi.nx';"):
        assert prohibited.search(example), example
    for folder in (sdk / "runtime", root / "compiler/runtime"):
        for old in ("bootstrap.c", "driver.h", "daemon.h", "dev.h", "debug.h", "text_batch.h"):
            assert not (folder / ("naxus_" + old)).exists()
        for unit in ("batch", "words", "verified", "jobs", "clock", "metadata", "streams",
                     "scratch", "pipes", "loopback", "capture", "interrupt", "environment", "llvm"):
            text = (folder / f"naxus_{unit}.c").read_text()
            assert not re.search(r"nx_bootstrap_|naxus_driver|NAXUS_(?:SDK|ENV|DEBUG|DEV|EDITOR|DAEMON)|"
                                 r"naxus-(?:compiler|editor|daemon|dev|debug|pm)|NX1 |Chrome|/usr/bin/clang", text), unit
    assert not list((sdk / "lib").glob("naxus_bootstrap*.o"))
    assert not (sdk / "bin/naxus-nx").exists()
    for name in ("naxus", "naxus-compiler", "naxus-editor", "naxus-daemon", "naxus-pm", "naxus-dev", "naxus-debug"):
        symbols = subprocess.check_output(["/usr/bin/nm", sdk / "bin" / name], text=True)
        assert "_nx_bootstrap_" not in symbols and "_nx_daemon_main" not in symbols, name
        assert ("_nx_llvm_emit" in symbols) == (name in ("naxus-compiler", "naxus-daemon")), name
    print("SDK sources, tool binaries and runtime inputs have no development bridge")
