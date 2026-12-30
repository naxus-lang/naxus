"""Check the current toolchain, excluding the isolated historical seed."""
import os
from pathlib import Path
import re
import subprocess

RETIRED = {"naxus_bootstrap.c", "naxus_driver.h", "naxus_daemon.h", "naxus_dev.h",
           "naxus_debug.h", "naxus_text_batch.h", "naxus_transfer.h", "bootstrap-ffi.nx"}
BRIDGE = re.compile(r"nx_bootstrap_|nx_daemon_main|bootstrap-ffi|native/host\.nx|naxus_driver")
TOOL = re.compile(r"""naxus-(?:compiler|editor|daemon|dev|debug|pm|lsp|migrate)\b|"""
                  r"""\b(?:name|tool|program|package|argv\[0\])\s*(?:==|!=|,)\s*"""
                  r"""["'](?:naxus|cli|compiler|editor|daemon|dev|debug|pm|lsp|migrate|tooling)["']""")
POLICY = re.compile(r"NAXUS_(?:SDK|ENV|DEBUG|DEV|EDITOR|DAEMON|REGISTRY)|NX1 |Chrome|/usr/bin/clang")
IMPORT = re.compile(r"""\bimport\s*(?:\*|\{[^{}]*\})\s*from\s*["']([^"']+)["']""")
INCLUDE = re.compile(r'^\s*#\s*(?:include|import)\s*"([^"]+)"', re.M)
SHARED = ("runtime", "packages", "standard")


def compiler_sources(sdk):
    # The source SDK plan checked against the Stage 2 and 3 linker trace
    # also supplies the ASan build. Keep the order of the real link.
    units = ("rt", "list", "io_binary", "io_text", "process", "file_kind", "path", "llvm",
             "child", "environment", "entries", "lines", "temporary", "words", "batch",
             "verified", "jobs", "clock", "metadata", "streams", "scratch", "sha256", "threads")
    return [str(sdk / f"runtime/naxus_{unit}.c") for unit in units]


def check_link_inputs(args):
    # Check expanded arguments, including names constructed from unit keys.
    for arg in args:
        name = Path(arg).name
        assert name not in RETIRED and not re.fullmatch(
            r"(?:lib)?(?:naxus_)?bootstrap(?:_debug)?\.(?:a|c|o)", name), arg


def uses_host_type(text):
    if "Host" not in text:
        return False
    # Match the Naxus lexer: // comments and single-line strings ending at
    # the next matching quote. A backslash does not escape that quote.
    code = re.sub(r"""//[^\n]*|"[^"\n]*"|'[^'\n]*'""", " ", text)
    return re.search(r"\bHost\b", code) is not None


def check_source(path, text, packages=()):
    # Shared sources have the same relative paths in the compiler and SDK.
    area = path.parts[0]
    assert path.name not in RETIRED and not path.match("native/host.nx"), path
    assert not BRIDGE.search(text), path
    if path.suffix == ".nx":
        assert not uses_host_type(text), path
    if area != "src" and path != Path("runtime/naxus_llvm.c"):
        assert "nx_llvm_" not in text, path
    if area in SHARED:
        assert not TOOL.search(text) and not POLICY.search(text), path
        assert not re.search(r"workspace:(?:tooling|cli|compiler|pm|debug|dev)\b", text), path
        if path.suffix in (".c", ".h", ".m", ".inc", ".S"):
            for target in INCLUDE.findall(text):
                resolved = Path(os.path.normpath(path.parent / target))
                assert any(resolved.is_relative_to(folder) for folder in SHARED), (path, target)
                assert resolved.name not in RETIRED and resolved.name != "naxus_llvm.c", (path, target)
        elif path.suffix in (".nx", ".mjs"):
            for target in IMPORT.findall(text):
                if target.startswith("@naxus/") and ".." not in Path(target).parts:
                    assert target.split("/")[1] in packages, (path, target)
                    continue
                resolved = Path(os.path.normpath(path.parent / target))
                assert target.startswith(("./", "../")) and resolved.is_relative_to(area), (path, target)
    if area in ("src", "tooling"):
        # The syntax image records the compiler's digest, without branching on its name.
        if path == Path("src/cli/package-syntax/main.nx"):
            text = text.replace('this.sha.file(args[0] + "/bin/naxus-compiler")', "")
        assert not TOOL.search(text), path


def sources(folder, prefix):
    packages = {p.name for p in (folder.parent / "packages/@naxus").glob("*") if p.is_dir()}
    for source in folder.rglob("*"):
        if source.suffix in (".nx", ".c", ".h", ".m", ".inc", ".S", ".ll", ".mjs", ".toml",
                             ".in", ".txt", ".types") and source.is_file():
            check_source(Path(prefix) / source.relative_to(folder), source.read_text(), packages)


def archives(sdk):
    # Unused members can be present even when dead stripping hides them in every tool.
    files = sorted(p for p in (sdk / "lib").rglob("*") if p.suffix in (".a", ".o"))
    assert files and not any("naxus_bootstrap" in file.name for file in files)
    symbols = subprocess.check_output(["/usr/bin/nm", "-A", *files], text=True)
    for line in symbols.splitlines():
        assert not re.search(r":(?:naxus_)?bootstrap(?:_debug)?\.o:|_nx_(?:bootstrap_|daemon_main|llvm_)", line), line


def mutations():
    for unit, suffix in (("bootstrap", ".c"), ("bootstrap_debug", ".o"), ("bootstrap", ".a")):
        try:
            check_link_inputs(["clang", f"runtime/naxus_{unit}{suffix}"])
        except AssertionError:
            continue
        raise AssertionError((unit, suffix))
    check_link_inputs(["clang", "/tmp/naxus-bootstrap-123/runtime/naxus_llvm.c"])
    for file, text in (
        ("src/driver/test.nx", "import { Host } from 'tooling';"),
        ("tooling/test.nx", "constructor(private host: Host)"),
        ("tooling/test.nx", r'let path = "\"; let host: Host; let end = "";'),
        ("migrate/test.nx", "import {\nHost\n} from 'tooling';"),
        ("src/test.nx", "import { f } from './native/bootstrap-ffi.nx';"),
        ("packages/io/test.nx", "import { PackageStore } from 'tooling';"),
        ("standard/test.nx", "import { Store } from '@naxus/tooling';"),
        ("standard/abi.ll", "declare i64 @nx_bootstrap_fs(ptr, ptr, ptr, i64)"),
        ("packages/io/test.nx", "import * from '../../tools/dev/src';"),
        ("standard/test.nx", "import { X } from '../tools/dev/src/x.nx';"),
        ("packages/io/naxus.toml", 'tools="workspace:tooling"'),
        ("src/native/linker/test.nx", 'if (name == "naxus-compiler") {}'),
        ("src/native/sdk/test.nx", 'if (package == "compiler") {}'),
        ("src/cli/package-syntax/main.nx", 'if (name == "naxus-compiler") {}'),
        ("packages/process/test.nx", 'return name == "naxus-debug";'),
        ("runtime/naxus_transfer.h", ""),
        ("runtime/new.h", '#include "../tooling/bridge.h"'),
        ("runtime/new.c", '#include "naxus_llvm.c"'),
        ("runtime/new.h", 'if (!strcmp(name, "naxus-pm")) {}'),
        ("runtime/new.c", "nx_bootstrap_info("),
        ("runtime/new.c", "nx_llvm_emit("),
    ):
        try:
            check_source(Path(file), text)
        except AssertionError:
            continue
        raise AssertionError((file, text))
    check_source(Path("packages/http/request.nx"), 'let header = "Host: localhost";')
    check_source(Path("standard/test.nx"), "import { Files } from '@naxus/io/files';", {"io"})
    check_source(Path("runtime/naxus_llvm.c"), "int nx_llvm_emit(void);")


def check(root, sdk):
    mutations()
    check_link_inputs(compiler_sources(root / "compiler"))
    for name in ("src", *SHARED):
        sources(root / "compiler" / name, name)
    for name in ("tooling/src", "cli/src", "cli/migrate", "tools/pm/src", "tools/dev/src", "tools/debug/src"):
        sources(root / name, name)
    for name in (*SHARED, "lib/migrate"):
        sources(sdk / name, name)
    # These assemble both development and distribution SDKs. seed.py is a
    # separate, pinned input used only to produce the transitional compiler.
    build = root / "compiler/scripts/bootstrap"
    for script in (build / "build-workspace.py", build / "test-sdk.py", *build.glob("*_member.py"),
                   root / ".github/scripts/release/package-mise.py"):
        text = script.read_text()
        assert not BRIDGE.search(text) and not any(name in text for name in RETIRED), script
    for base in (root / "compiler", sdk):
        for unit in ("batch", "words", "verified", "jobs", "clock", "metadata", "streams",
                     "scratch", "pipes", "loopback", "capture", "interrupt", "environment", "llvm"):
            assert (base / f"runtime/naxus_{unit}.c").is_file(), unit
    for path in sdk.rglob("*"):
        assert path.name not in RETIRED, path
        assert path.name not in ("naxus-nx", "standard-source", "standard-compiler", "workspace-seed", "stage0"), path
    archives(sdk)
