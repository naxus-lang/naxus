"""Run the full HTTP and pool suites with the self-hosted SDK, using private sources and ports."""
import argparse
from pathlib import Path
from runpy import run_path
from shutil import copytree
import socket
import subprocess
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]


def port():
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        return reservation.getsockname()[1]


def test(sdk, name, workers):
    with TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        src = copytree(ROOT/"examples"/name, work/name)
        main, config = src/"main.nx", src/"http-config.nx"
        number = port()
        placeholder = "listen(19084)" if name == "web" else "listen(19085)"
        assert placeholder in main.read_text()
        main.write_text(main.read_text().replace(placeholder, f"listen({number})"))
        text = config.read_text().replace("configure(): void {", 'configure(): void {\n    this.http.bind("127.0.0.1");')
        if name == "web-pg":
            assert "this.http.limits(1," in text
            text = text.replace("this.http.limits(1,", f"this.http.limits({workers},")
        if name == "web-pg" and workers == 1:
            # The native startup must reject an invalid configuration
            # before it can silently use default connection parameters.
            before = 'this.pool.configure("application_name=naxus_m24", 2, 8, 1000);'
            assert text.count(before) == 1
            for invalid in (before.replace(", 2,", ", false,"), before.replace(", 1000", ""),
                            before + "\n    " + before):
                config.write_text(text.replace(before, invalid))
                rejected = subprocess.run([sdk/"bin/naxus", "check", main], cwd=work, text=True,
                                          capture_output=True, timeout=30)
                assert rejected.returncode == 1 and "provider configuration" in rejected.stdout, rejected
            print("invalid pool argument, arity and duplicate setup rejected")
        config.write_text(text)
        out = work/"out"
        subprocess.run([sdk/"bin/naxus-compiler", "build", main, sdk, out, "--release"],
                       cwd=work, check=True, timeout=60)
        suite = run_path(str(ROOT/"scripts"/f"test-{name}.py"))
        print(name, workers, "workers", flush=True)
        if name == "web":
            suite["launch"](out/"naxus", suite["run"], port=number)
        else:
            suite["test"](out/"naxus", port=number, db_port=port())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path)
    args = parser.parse_args()
    for case, workers in [("web", 4), ("web-pg", 1), ("web-pg", 4)]:
        test(args.sdk.resolve(), case, workers)
