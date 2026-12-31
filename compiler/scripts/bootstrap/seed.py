"""Recover the workspace compiler from a pinned release and a main-tree snapshot."""
from hashlib import sha256
import os
from pathlib import Path
import runpy
import shutil
import subprocess
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[3]
cached_build = runpy.run_path(str(Path(__file__).with_name("ci_cache.py")))["cached_build"]
ALPHA = "0b1fa4f43937f1ba898e8dbcd52502c8b4771338"
WORKSPACE = "81f9c7f17ac5655ef5a8bfa32aaa362ecf04aae7"
URL = ("https://github.com/naxus-lang/naxus/releases/download/v0.1.0-alpha.2/"
       "naxus-0.1.0-alpha.2-macos-arm64.tar.gz")
ARCHIVE = "663fc9e53cc551433d17800c3c2b6b48b83765688971d31f3b02acb370aa5394"
IR = "d2250477a57c31f0440d55be82b10b953e7f0f0cc6f3c81b9c51f467d4e6df98"


def snapshot(revision, directory, *paths):
    directory.mkdir()
    data = subprocess.check_output(["git", "archive", revision, *paths], cwd=ROOT)
    subprocess.run(["tar", "-xf", "-"], input=data, cwd=directory, check=True)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def bridge(source, dest):
    # Only for this exact transition commit. Spell its 11 import forms with
    # the old relative paths. Do not modify a declaration or the real inputs.
    shutil.copytree(source / "compiler/src", dest)
    shutil.copytree(source / "tooling/src", dest / "tooling")
    locations = {
        "Errors": "diagnostic/errors", "SyntaxError": "diagnostic/syntax-error",
        "Host": "native/host", "JsLiteral": "text/js-literal", "Numbers": "text/numbers",
        "Manifest": "project/manifest", "PackageStore": "project/package-store",
        "PackageGraph": "project/package-graph", "nx_bootstrap_info": "native/bootstrap-ffi",
        "nx_bootstrap_info, nx_bootstrap_fs": "native/bootstrap-ffi",
    }
    count = 0
    for path in dest.rglob("*.nx"):
        text = path.read_text()
        if "from 'tooling'" not in text:
            continue
        prefix = os.path.relpath(dest, path.parent) + "/tooling/"
        for names in (*locations, "Host, PackageStore", "Manifest, PackageStore"):
            before = "import { " + names + " } from 'tooling';"
            if before in text:
                parts = [names] if names in locations else names.split(", ")
                text = text.replace(before, "\n".join(
                    "import { " + name + " } from '" + prefix + locations[name] + ".nx';"
                    for name in parts))
                count += 1
        path.write_text(text)
    if count != 95:
        raise ValueError(f"unexpected transition inputs: {count}")


def restore(work):
    archive = work / "alpha.tar.gz"
    if os.environ.get("NAXUS_ALPHA_ARCHIVE"):
        shutil.copyfile(os.environ["NAXUS_ALPHA_ARCHIVE"], archive)
    else:
        subprocess.run(["curl", "--proto", "=https", "--fail", "--location", "--retry", "3",
                        "--silent", "--show-error", "-o", archive, URL], check=True)
    if digest(archive) != ARCHIVE:
        raise ValueError("alpha.2 SHA-256 mismatch")
    alpha = work / "alpha"
    alpha.mkdir()
    subprocess.run(["tar", "-xzf", archive], cwd=alpha, check=True)
    driver = alpha / "bin/naxus-compiler"
    version = subprocess.check_output([driver, "--version"], text=True).strip()
    if version != "naxus 0.1.0-alpha.2 (self-hosted)":
        raise ValueError(version)
    origin = dict(url=URL, version=version, sha256=ARCHIVE, compiler=digest(driver), source=WORKSPACE)
    print("Seed:", origin, flush=True)
    source = work / "workspace"
    snapshot(WORKSPACE, source, "compiler/src", "compiler/packages", "compiler/runtime",
             "compiler/naxus.toml", "tooling", "naxus.workspace.toml", "cli/naxus.toml",
             "tools/dev/naxus.toml", "tools/debug/naxus.toml", "tools/pm/naxus.toml")
    sdk = source / "compiler"
    (sdk / "lib").mkdir()
    backend = "libnaxus_llvm.dylib"
    shutil.copyfile(alpha / "lib" / backend, sdk / "lib" / backend)
    staging = work / "relative"
    bridge(source, staging)
    for name, src in (("bridge", staging), ("workspace-seed", sdk / "src")):
        out = work / name
        cached_build(name, [WORKSPACE, ARCHIVE, digest(driver)], out, ("main.ll", "main.o", "naxus"),
                     lambda: subprocess.run([driver, "build", src / "main.nx", sdk, out, "--release"],
                                            cwd=work, check=True, timeout=600))
        products = {key: digest(out / key) for key in ("main.ll", "main.o", "naxus")}
        if products["main.ll"] != IR or (name != "bridge" and products != origin["bridge"]):
            raise ValueError(f"{name}: unexpected transition products: {products}")
        print(name, products, flush=True)
        origin[name] = products
        driver = out / "naxus"
    return driver, origin


# The workspace seed predates standard OS calls. Build the last compiler
# which recognizes them but does not itself need them from immutable sources.
# Keep that compiler and its runtime entirely outside the SDK being assembled.
STANDARD = "64b40743912f0251c40032c1b19b6633440ac763"


def standard_seed(driver, work, backend):
    # A current SDK already knows these calls. It no longer understands
    # the ABI used by the historical compiler, so use it directly.
    runtime = driver.parent.parent / "runtime"
    if (runtime / "naxus_llvm.c").is_file() and (runtime / "naxus_clock.c").is_file():
        return driver, dict(compiler=digest(driver), source="installed")
    # The predecessor rejects nested workspaces. Build beside the current
    # snapshot and keep the checked inputs under the stage sandbox's deny rule.
    with TemporaryDirectory(dir=work.parent) as outside:
        source = Path(outside) / "standard-source"
        result = build_standard(driver, source, work / "standard-compiler", backend)
        source.rename(work / "standard-source")
        return result


def build_standard(driver, source, out, backend):
    snapshot(STANDARD, source, "compiler/src", "compiler/packages", "compiler/runtime",
             "compiler/naxus.toml", "tooling", "naxus.workspace.toml", "cli/naxus.toml",
             "tools/dev/naxus.toml", "tools/debug/naxus.toml", "tools/pm/naxus.toml")
    sdk = source / "compiler"
    (sdk / "lib").mkdir()
    shutil.copyfile(backend, sdk / "lib/libnaxus_llvm.dylib")
    cached_build("standard", [STANDARD, digest(driver), digest(backend)], out,
                 ("main.ll", "main.o", "naxus"),
                 lambda: subprocess.run([driver, "build", sdk / "src/main.nx", sdk, out, "--release"],
                                        cwd=source, check=True, timeout=600))
    products = {key: digest(out / key) for key in ("main.ll", "main.o", "naxus")}
    print("standard seed", STANDARD, products, flush=True)
    return out / "naxus", dict(source=STANDARD, compiler=digest(driver), products=products)
