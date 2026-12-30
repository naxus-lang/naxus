"""Assemble the isolated Map comparison SDK. Never edit the supplied SDK."""
from pathlib import Path
import os
import re
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "standard/map"
BINDINGS = ROOT / "scripts/bootstrap/map"
MODES = (("debug", "-O0", "_debug"), ("release", "-O2", ""))


def run(*args, cwd=None, sdk=None):
    options = dict(cwd=cwd, check=True, text=True, capture_output=True, timeout=120)
    if sdk:
        options["env"] = dict(os.environ, NAXUS_SDK=str(sdk))
    result = subprocess.run(args, **dict(options, check=False))
    assert not result.returncode, (args, result.stdout, result.stderr)
    return result.stdout


def symbols(obj):
    return run("/usr/bin/nm", "-gUj", obj).splitlines()


def prepare(sdk, work):
    module = work / "module"
    target = work / "trial"
    shutil.copytree(SOURCE, module / "src", ignore=shutil.ignore_patterns("*.in", "*.c"))
    shutil.copyfile(SOURCE / "naxus.toml.in", module / "naxus.toml")
    shutil.copytree(sdk, target)
    for mode, opt, suffix in MODES:
        flags = ["--release"] if suffix == "" else []
        run(sdk / "bin/naxus", "build", *flags, cwd=module, sdk=sdk)
        out = module / "out" / mode
        obj = out / "map-runtime.nxi.o"
        ir = (out / "map-runtime.nxi.ll").read_text()
        prefix, = set(re.findall(r"^_(nxlib_[a-f0-9]{64}_)MapStore\.", "\n".join(symbols(obj)), re.M))
        assert "@naxus_map_" not in ir and "@naxus_list_" not in ir
        assert re.search(r"%row.MapHead = type \{ i64, i64, i64, i64, i64, i64 \}", ir)
        assert re.search(r"%row.MapCell = type \{ i64, i64, i64, i64, i64, i64, i64 \}", ir)
        undefined = set(run("/usr/bin/nm", "-uj", obj).splitlines())
        assert all(s.startswith("_nx_raw_") or s == "_naxus_string_free" for s in undefined), undefined
        binding = out / "map.o"
        run("/usr/bin/clang", opt, "-Werror", "-I", sdk / "runtime", f'-DNX_MAP_PREFIX="{prefix}"',
            "-c", SOURCE / "adapter.c", "-o", binding)
        imports = {s for s in run("/usr/bin/nm", "-uj", binding).splitlines() if s.startswith("_nxlib_")}
        assert imports and imports <= set(symbols(obj)), imports
        assert not any(s.startswith("_naxus_map_") for s in run("/usr/bin/nm", "-uj", binding).splitlines())
        archive = target / "lib" / f"libnaxus_core{suffix}.a"
        before = sorted(s for s in symbols(archive) if s.startswith("_naxus_map_"))
        assert before and len(before) == len(set(before))
        run("/usr/bin/ar", "rcs", archive, binding, obj)
        after = sorted(s for s in symbols(archive) if s.startswith("_naxus_map_"))
        assert before == after, (before, after)
        assert run("/usr/bin/ar", "t", archive).splitlines().count("map.o") == 1
    return target
