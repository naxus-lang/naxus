"""ADR 0072 through the current SDK's checker, Native build and executable."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


DRAIN = ("let q = new Channel<int>(2); q.send(3); q.send(7); q.close(); "
         "console.log(q.receive()); console.log(q.receive());")
EMPTY = "let q = new Channel<int>(1); "
ERROR = "naxus: unhandled error\n"


def waiter(operation):
    # Synchronize with the worker immediately before its blocking operation.
    return """
    let ready = new Channel<int>(1);
    Thread.scope(scope => {
      let job = scope.spawn(() => {
        ready.send(1);
        %s
      });
      console.log(ready.receive());
      q.close();
      job.join();
    });""" % operation


def check_channels(sdk):
    cli = sdk / "bin/naxus"
    env = os.environ.copy()
    env.pop("NAXUS_SDK", None)
    cases = [
        ("close", EMPTY + "q.close();", "", ""),
        ("repeated", EMPTY + "q.close(); q.close();", "", ""),
        ("open", EMPTY + "q.send(42); console.log(q.receive());", "42\n", ""),
        ("drain", DRAIN, "3\n7\n", ""),
        ("drained", DRAIN + "q.receive();", "3\n7\n", ERROR),
        ("closed-send", EMPTY + "q.close(); q.send(3);", "", ERROR),
        ("closed-receive", EMPTY + "q.close(); q.receive();", "", ERROR),
        ("waiting-receive", EMPTY + waiter("q.receive();"), "1\n", ERROR),
        ("waiting-send", EMPTY + "q.send(3);" + waiter("q.send(7);"), "1\n", ERROR),
        ("worker-close", EMPTY + """
          Thread.scope(scope => {
            let job = scope.spawn(() => { q.send(9); q.close(); });
            job.join();
          });
          console.log(q.receive());
          q.receive();""", "9\n", ERROR),
    ]
    rejected = [
        ("q.close(1);", "unexpected arguments"),
        ("q.close(1, 2);", "unexpected arguments"),
        ("let n: int = q.close();", "void"),
        ("q.receive(1);", "unexpected arguments"),
        ("q.send();", "missing channel value"),
        ("q.send(true);", "expected int"),
    ]
    with TemporaryDirectory(prefix="channel-") as folder:
        root = Path(folder).resolve()

        def project(name, body):
            path = root / name
            path.mkdir()
            (path / "naxus.toml").write_text('name="app"\nversion="1"\nentry="main.nx"\ntarget="native"\n')
            (path / "main.nx").write_text("class App { run() {\n" + body + "\nreturn 0.0; } }\n")
            return path

        def invoke(path, *args, status=0, timeout=30):
            result = subprocess.run(args, cwd=path, env=env, capture_output=True, text=True, timeout=timeout)
            assert result.returncode == status, (path.name, result)
            return result.stdout, result.stderr

        profiles = (("debug", ()), ("release", ("--release",)))
        for name, body, output, error in cases:
            path = project(name, body)
            invoke(path, cli, "check")
            for profile, flags in profiles:
                invoke(path, cli, "build", *flags)
                result = invoke(path, path / "out" / profile / "app", status=int(bool(error)), timeout=5)
                assert result == (output, error), (name, profile, result)

        for i, (body, reason) in enumerate(rejected):
            path = project(f"invalid-{i}", EMPTY + body)
            diagnostic = invoke(path, cli, "check", status=1)
            assert reason in "".join(diagnostic), (body, diagnostic)
            for profile, flags in profiles:
                assert invoke(path, cli, "build", *flags, status=1) == diagnostic, (profile, body)
                assert not (path / "out" / profile / "app").exists()
    print(f"Channel.close: {len(cases)} executions and {len(rejected)} rejections per Native profile")


if __name__ == "__main__":
    check_channels(Path(sys.argv[1]).resolve())
