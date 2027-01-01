"""Exercise a local, unpublished SDK and atomic rollback in a private directory."""
import argparse
from hashlib import sha256
import json
import os
import runpy
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
LSP = ROOT.parent / "tools/lsp"
# Published SHA-256 sidecars of the two macOS arm64 prereleases.
RELEASES = {
    "0.1.0-alpha.1": "2b3231fbf07c95f7dcb9b52fa2d0a6399595b33168bc0340ba09835c0d1993d7",
    "0.0.1-preview.1": "33eee50c2cb2f9aaadff1843a3b91ff4dd6d31d41b4dabef41fe5bffe71d8bf5",
}


def digest(file):
    return sha256(file.read_bytes()).hexdigest()


def build_archives(sdk, compiler=None, standard=ROOT / "standard"):
    # Keep object boundaries so ld can select the members used by the IR.
    # All inputs come from this SDK's verified runtime snapshot.
    groups = {"core": ("rt_native.c", "legacy_prefix.c", "list.c", "map.c", "json.c"),
              "application_json": ("application_json.c",),
              "host": ("io_binary.c", "io_text.c", "process.c", "path.c", "file_kind.c"),
              "child": ("child.c",),
              "environment": ("environment.c",),
              "entries": ("entries.c",),
              "lines": ("lines.c",),
              "temporary": ("temporary.c",),
              "transfer": ("transfer.c",),
              "words": ("words.c",),
              "batch": ("batch.c",),
              "verified": ("verified.c",),
              "jobs": ("jobs.c",),
              "clock": ("clock.c",),
              "metadata": ("metadata.c",),
              "streams": ("streams.c",),
              "scratch": ("scratch.c",),
              "pipes": ("pipes.c",),
              "loopback": ("loopback.c",),
              "capture": ("capture.c",),
              "interrupt": ("interrupt.c",),
              "sha256": ("sha256.c",),
              "tasks": ("tasks.c", "switch.S", "reactive.c", "observers.c")}
    with TemporaryDirectory(prefix="naxus-archives-") as d:
        text_units = ()
        text_storage = {}
        list_units = {}
        # The development SDK supplies a checked compiler. The standalone
        # runtime and release assembly keep their single-source link.
        if compiler is not None:
            from llvm_object import ir_object
            from search_member import INDEX, SUFFIX, debug_runtime, runtime_flags
            from text_member import EQUAL
            from count_member import LENGTH
            text_units = ("naxus_string_bytes.ll", EQUAL + ".ll", "naxus_string_starts_with.ll",
                          SUFFIX + ".ll", INDEX + ".ll", LENGTH + ".ll")
            builder = Path(__file__).with_name("text_member.py").resolve()
            subprocess.run([sys.executable, "-B", builder, sdk, Path(d) / "text", compiler, standard], check=True)
            groups["core"] = tuple(unit for unit in groups["core"] if unit != "legacy_prefix.c") + text_units
            # Older SDK snapshots still need the runtime they shipped with.
            if "NX_STANDARD_CURSOR" in (sdk / "runtime/naxus_rt.c").read_text():
                import text_storage as utf8
                text_storage = utf8.members(sdk, Path(d) / "utf8", compiler, standard)
                groups["core"] += tuple(text_storage)
            storage = runpy.run_path(str(Path(__file__).with_name("list_member.py")))
            list_units = storage["development_units"](sdk, Path(d) / "list", compiler=compiler,
                                                     source=standard / "list")
            groups["core"] = storage["archive_units"](groups["core"], list_units)
            builder = Path(__file__).with_name("decimal_storage.py").resolve()
            subprocess.run([sys.executable, "-B", builder, sdk, d, compiler, standard], check=True)
            groups["core"] += ("decimal.ll", "json_decimal.c")
            # Only development archives have a checked compiler and
            # standard snapshot. Source SDKs keep their standalone C unit.
            builder = Path(__file__).with_name("map_storage.py").resolve()
            subprocess.run([sys.executable, "-B", builder, sdk, d, compiler, standard], check=True)
            builder = Path(__file__).with_name("resource_storage.py").resolve()
            subprocess.run([sys.executable, "-B", builder, d, compiler, standard / "resource"], check=True)
            groups["core"] += ("resource.ll",)
        for level, suffix in ((0, "_debug"), (2, "")):
            for group, units in groups.items():
                objects = []
                for unit in units:
                    obj = Path(d) / (Path(unit).stem + ".o")
                    flags = []
                    source = sdk / "runtime" / ("naxus_" + unit)
                    if compiler is not None and unit in ("rt_native.c", "json.c"):
                        flags.append("-DNX_SPLIT_DECIMAL")
                    if unit == "json_decimal.c":
                        source = sdk / "runtime/naxus_json.c"
                        flags.append("-DNX_JSON_DECIMAL_ONLY")
                    if text_units and unit == "rt_native.c":
                        if text_storage:
                            flags.extend(("-DNX_SPLIT_TEXT", "-DNX_STANDARD_CURSOR"))
                        flags.append("-DNX_STANDARD_BYTES")
                        flags.extend(runtime_flags(Path(d) / "text", source))
                        if level == 0:
                            objects.extend(debug_runtime(Path(d) / "text", source, flags))
                            continue
                    if unit in text_units:
                        source = Path(d) / "text" / unit
                        if level == 0 and unit == LENGTH + ".ll":
                            flags.extend(("-fno-experimental-isel", "-mllvm", "-optimize-regalloc=1"))
                        if level == 0 and unit == EQUAL + ".ll":
                            # Keep the two views and their length in registers
                            # through the null checks. This Debug member has one
                            # function, aligned like the scalar search entry.
                            flags.extend(("-mllvm", "-optimize-regalloc=1",
                                          "-mllvm", "-align-all-functions=5"))
                    if unit in text_storage:
                        source = text_storage[unit]
                        flags.extend(utf8.codegen_flags(level))
                    if unit in list_units:
                        source = list_units[unit]
                        flags.extend(storage["codegen_flags"](unit, level))
                    if unit == "decimal.ll":
                        source = Path(d) / "storage.ll"
                    if compiler is not None and unit == "map.c":
                        source = Path(d) / "map/map.ll"
                    if unit == "resource.ll":
                        source = Path(d) / unit
                    if source.suffix == ".ll":
                        ir_object(source, obj, f"-O{level}", *flags)
                    else:
                        subprocess.run(["/usr/bin/clang", f"-O{level}", *flags, "-c", source, "-o", obj],
                                       check=True)
                    objects.append(obj)
                archive = sdk / "lib" / f"libnaxus_{group}{suffix}.a"
                # Replacing named members alone would retain stale seed objects.
                fresh = Path(d) / archive.name
                subprocess.run(["/usr/bin/ar", "rcs", fresh, *objects], check=True,
                               env={**os.environ, "ZERO_AR_DATE": "1"})
                shutil.move(fresh, archive)


def build_editor(work, sdk):
    entry = work / "naxus-compiler/src/cli/editor/main.nx"
    editor = sdk / "bin/naxus-editor"
    with TemporaryDirectory(prefix="naxus-editor-") as d:
        out = Path(d) / "editor"
        subprocess.run([sdk / "bin/naxus", "build", entry, sdk, out, "--release"],
                       check=True, timeout=180)
        shutil.copy2(out / "naxus", editor)
    (sdk / "lib/naxus-editor-v2").write_text(digest(editor) + "\n")


def build_daemon(work, sdk):
    entry = work / "naxus-compiler/src/cli/daemon/main.nx"
    daemon = sdk / "bin/naxus-daemon"
    with TemporaryDirectory(prefix="naxus-daemon-") as d:
        out = Path(d) / "daemon"
        subprocess.run([sdk / "bin/naxus", "build", entry, sdk, out, "--release"],
                       check=True, timeout=180)
        shutil.copy2(out / "naxus", daemon)
    (sdk / "lib/naxus-daemon-v1").write_text(digest(daemon) + "\n")


def build_browser_tool(sdk, tool):
    # Keep the loopback socket and child transport out of other SDK tools.
    driver = sdk / "bin/naxus-compiler"
    if tool == "debug":
        shutil.copy2(ROOT.parent / "tools/debug/browser/browser.js", sdk / "lib/naxus-browser.js")
        shutil.copy2(ROOT.parent / "tools/debug/browser/state.js", sdk / "lib/naxus-state.js")
        shutil.copy2(ROOT.parent / "tools/debug/browser/components.js", sdk / "lib/naxus-components.js")
    if tool == "dev":
        browser = ROOT.parent / "tools/dev/browser"
        client = (browser / "literals.js").read_text() + (browser / "client.js").read_text()
        (sdk / "lib/naxus-hmr.js").write_text("(() => {\n" + client + "})();\n")
    with TemporaryDirectory(prefix=f"naxus-{tool}-") as tmp:
        out = Path(tmp) / tool
        entry = ROOT.parent / "tools" / tool / "src/main.nx"
        subprocess.run([driver, "build", entry, sdk, out, "--release"], check=True, timeout=180)
        shutil.copy2(out / "naxus", sdk / f"bin/naxus-{tool}")


def install_migration(sdk):
    # Compile only on use. Ordinary SDK tools do not require libpq.
    source = ROOT.parent / "cli/migrate"
    dest = sdk / "lib/migrate"
    dest.mkdir(exist_ok=True)
    for f in source.glob("*.nx"):
        shutil.copy2(f, dest / f.name)
    shutil.copy2(source / "naxus-migrate", sdk / "bin/naxus-migrate")


def build_tools(sdk):
    install_migration(sdk)
    binary = sdk / "bin"
    driver = binary / "naxus-compiler"
    shutil.copy2(binary / "naxus", driver)
    env = dict(os.environ, NAXUS_SDK=str(sdk))
    for path, tool in (("cli", "naxus"), ("tools/pm", "naxus-pm")):
        project = ROOT.parent / path
        subprocess.run([driver, "build", "--release"], cwd=project, env=env, check=True)
        product = ROOT.parent / ".naxus/out" / project.name / "release" / project.name
        shutil.copy2(product, binary / tool)
    for tool in ("dev", "debug"):
        build_browser_tool(sdk, tool)
    subprocess.run([binary / "naxus", "--package", "pm", "check"], cwd=ROOT.parent, env=env, check=True)


def build_package_syntax(work, sdk):
    entry = work / "naxus-compiler/src/cli/package-syntax/main.nx"
    with TemporaryDirectory(prefix="naxus-package-syntax-") as folder:
        out = Path(folder) / "builder"
        subprocess.run([sdk / "bin/naxus-compiler", "build", entry, sdk, out, "--release"],
                       check=True, timeout=180)
        subprocess.run([out / "naxus", sdk], check=True, timeout=60)


def checksums(sdk):
    manifest = sdk / "SHA256SUMS"
    manifest.write_text("".join(f"{digest(f)}  {f.relative_to(sdk)}\n"
                                for f in sorted(sdk.rglob("*")) if f.is_file() and f != manifest))


def assemble(work, destination, server, *, development=False):
    report = json.loads((work / "report.json").read_text())
    binary = work / "release-3/naxus"
    assert digest(binary) == report["products"]["release-2"]["naxus"] == report["products"]["release-3"]["naxus"]
    return assemble_with(work, destination, server, binary, report["input"], development=development)


def assemble_with(work, destination, server, binary, inputs, *, development=False):
    destination.mkdir()
    (destination / "bin").mkdir()
    shutil.copy2(binary, destination / "bin/naxus")
    shutil.copy2(server, destination / "bin/naxus-lsp")
    for name, expected in inputs.items():
        if development and name.startswith("standard/"):
            assert digest(work / name) == expected
        if not name.startswith("SDK 日本/"):
            continue
        src = work / name
        target = destination / src.relative_to(work / "SDK 日本")
        assert digest(src) == expected
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, target)
    build_archives(destination, destination / "bin/naxus" if development else None, work / "standard")
    build_editor(work.resolve(), destination.resolve())
    build_daemon(work.resolve(), destination.resolve())
    build_tools(destination.resolve())
    build_package_syntax(work.resolve(), destination.resolve())
    templates = destination / "templates"
    for file in (ROOT / "rust-compiler/src/templates").rglob("*.nx"):
        target = templates / file.relative_to(ROOT / "rust-compiler/src/templates")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, target)
    shutil.copytree(ROOT / "templates", templates, dirs_exist_ok=True)
    shutil.copyfile(ROOT / "examples/main.nx", templates / "main.nx")
    (templates / "greeting-service.nx").write_text(
        'class GreetingService {\n  text() {\n    return "Hello, Naxus!";\n  }\n}\n')
    (destination / "licenses").mkdir()
    for name in ("LICENSE", "LICENSE-MIT", "LICENSE-APACHE", "THIRD_PARTY.md", "backend/llvm/LICENSE-LLVM.txt"):
        shutil.copy2((ROOT if name.startswith("backend/") else ROOT.parent) / name, destination / "licenses")
    shutil.copyfile(LSP / "LICENSE", destination / "licenses/LICENSE-LSP")
    return {str(f.relative_to(destination)): digest(f) for f in sorted(destination.rglob("*")) if f.is_file()}


def exercise(prefix, archives, candidate):
    home = prefix / "empty-home"
    home.mkdir()
    env = {"HOME": str(home), "TMPDIR": str(prefix), "PATH": "/usr/bin:/bin", "LC_ALL": "C"}
    link = prefix / "current"
    mise = shutil.which("mise")
    if not mise:
        raise RuntimeError("mise is required for isolated offline installation")
    env.update(MISE_OFFLINE="1", MISE_NOT_FOUND_AUTO_INSTALL="0",
               MISE_DATA_DIR=str(prefix / "data"), MISE_CACHE_DIR=str(prefix / "cache"),
               MISE_CONFIG_DIR=str(prefix / "config"), MISE_STATE_DIR=str(prefix / "state"))
    development = prefix / "naxus-dev.tar.gz"
    with tarfile.open(development, "w:gz") as tar:
        for file in sorted(candidate.rglob("*")):
            if file.is_file():
                tar.add(file, arcname=file.relative_to(candidate).as_posix())
    installed = {}

    def install(version, archive, checksum):
        workspace = prefix / ("install-" + version)
        workspace.mkdir()
        config = workspace / "mise.toml"
        settings = (f'[tools."http:naxus"]\nversion = "{version}"\nurl = "{archive.as_uri()}"\n'
                    f'checksum = "sha256:{checksum}"\nbin_path = "bin"\n')

        def command(*args, fail=False):
            p = subprocess.run([mise, *args], cwd=workspace, env=env,
                               capture_output=True, text=True, timeout=120)
            if fail:
                assert p.returncode and "checksum" in p.stderr.lower(), p.stderr
            elif p.returncode:
                raise RuntimeError(f"{args}: {p.stderr}")
            return p.stdout.strip()

        if archive == development:
            config.write_text(settings.replace(checksum, "0" * 64))
            command("trust")
            command("install", fail=True)
        config.write_text(settings)
        command("trust")
        command("install")
        binary = Path(command("which", "naxus")).resolve()
        assert prefix in binary.parents and binary.name == "naxus"
        installed[version] = binary.parents[1]

    def activate(root, label):
        staging = prefix / "incoming"
        staging.symlink_to(root, target_is_directory=True)
        staging.replace(link)
        exe = link / "bin/naxus"
        assert digest(exe) == digest(root / "bin/naxus")
        def run(*argv, cwd=prefix, custom=env):
            p = subprocess.run(argv, cwd=cwd, env=custom, capture_output=True, text=True, timeout=120)
            if p.returncode:
                raise RuntimeError(f"{argv}: {p.returncode} {p.stdout} {p.stderr}")
            return p.stdout
        version = run(exe, "--version").strip()
        assert label in version, version
        run(exe, "doctor")
        folder = prefix / "demo"
        if not folder.exists():
            run(exe, "new", "demo")
        assert "Hello, Naxus!" in run(exe, "run", cwd=folder)
        if label == "self-hosted":
            assert (link / "lib/naxus-editor-v2").read_text().strip() == digest(link / "bin/naxus-editor")
            assert (link / "lib/naxus-daemon-v1").read_text().strip() == digest(link / "bin/naxus-daemon")
            for mode in ("off", "fresh", "reuse"):
                run(sys.executable, LSP / "scripts/test-lsp.py", link / "bin/naxus-lsp", link,
                    custom={**env, "NAXUS_DAEMON": mode})
        print("activated", version, digest(exe)[:12], flush=True)

    for version, expected in RELEASES.items():
        archive = archives / f"naxus-{version}-macos-arm64.tar.gz"
        if digest(archive) != expected:
            raise RuntimeError(f"checksum mismatch: {archive.name}")
        install(version, archive, expected)
    dev = "0.1.0-dev"
    install(dev, development, digest(development))
    for f in candidate.rglob("*"):
        if f.is_file():
            assert digest(f) == digest(installed[dev] / f.relative_to(candidate))
    alpha, preview = RELEASES
    for version in (alpha, dev, alpha, preview, dev):
        activate(installed[version], "self-hosted" if version == dev else version)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stages", type=Path, help="completed check-bootstrap-stages evidence")
    parser.add_argument("archives", type=Path, help="directory containing both published .tar.gz files")
    parser.add_argument("--keep", type=Path, help="new directory for the development SDK only")
    parser.add_argument("--server", type=Path, default=LSP / "target/release/naxus-lsp")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="naxus-sdk-") as temp:
        root = Path(temp).resolve()
        candidate = (args.keep or root / "SDK 開発版").resolve()
        manifest = assemble(args.stages.resolve(), candidate, args.server.resolve(), development=True)
        exercise(root, args.archives.resolve(), candidate)
        assert all(digest(candidate / f) == expected for f, expected in manifest.items())
        print("SDK installation and rollback verified", len(manifest), "files")


if __name__ == "__main__":
    main()
