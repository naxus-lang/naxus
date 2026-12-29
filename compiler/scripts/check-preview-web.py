"""Run the Rust-era AOT preview and the current native preview on private ports."""
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory

from self_hosting.fixture import ROOT, rust_fixture, workspace_sdk


def check(work, sdk, legacy):
    src = work / "web"
    if legacy:
        old = rust_fixture(work / "legacy")
        src = old / "examples/web"
    else:
        shutil.copytree(ROOT / "examples/web", src)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    entry = src / "main.nx"
    config = src / "http-config.nx"
    assert "listen(19084)" in entry.read_text() and "this.http.limits(" in config.read_text()
    entry.write_text(entry.read_text().replace("listen(19084)", f"listen({port})"))
    config.write_text(config.read_text().replace("this.http.limits(", 'this.http.bind("127.0.0.1"); this.http.limits('))
    if legacy:
        exe = work / "legacy-web"
        subprocess.run([sys.executable, "-B", "scripts/build-web.py", entry, "--compiler",
                        old / "bin/naxus", "-o", exe], check=True, cwd=ROOT)
    else:
        out = work / "native"
        subprocess.run([sdk / "bin/naxus-compiler", "build", entry, sdk, out, "--release"], check=True)
        exe = out / "naxus"
    subprocess.run([sys.executable, "-B", "scripts/preview-health.py", exe, str(port)], cwd=ROOT, check=True)


with TemporaryDirectory() as tmp:
    sdk = workspace_sdk()
    for legacy in (True, False):
        check(Path(tmp).resolve(), sdk, legacy)
