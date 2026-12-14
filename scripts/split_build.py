"""Build native code with class-based splitting. Use --external to compare llvm-split."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

ROOT = Path(__file__).resolve().parents[1]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def command(*args):
    subprocess.run(args, check=True)


def clang_path():
    if sys.platform == "darwin":
        return subprocess.check_output(["xcrun", "--find", "clang"], text=True).strip()
    return shutil.which("clang") or "clang"


def identity(tool):
    path = Path(tool).resolve(strict=True)
    stat = path.stat()
    return [str(path), stat.st_size, stat.st_mtime_ns,
            subprocess.check_output([tool, "--version"], text=True)]


def compile_unit(clang, flags, tools, part, obj, directory):
    """Return True only when both the action and cached object match."""
    action = digest(tools + json.dumps(flags).encode() + part.read_bytes())
    saved = directory / obj.name
    record = saved.with_suffix(".sha256")
    try:
        # Link the exact bytes we checked, even during concurrent builds.
        entry = record.read_bytes()
        if entry[:64] == action.encode():
            data = saved.read_bytes()
            if entry == (action + digest(data)).encode():
                obj.write_bytes(data)
                return True
    except FileNotFoundError:
        pass
    command(clang, *flags, part, "-o", obj)
    temp = obj.parent / "publish"
    data = obj.read_bytes()
    temp.write_bytes(data)
    temp.replace(saved)
    temp.write_bytes((action + digest(data)).encode())
    temp.replace(record)
    return False


class Builder:
    def __init__(self, compiler, cache):
        self.compiler = Path(compiler).resolve(strict=True)
        self.cache = Path(cache).resolve()
        self.clang = clang_path()
        self.splitter = shutil.which("llvm-split")
        env = {k: os.environ.get(k) for k in (
            "SDKROOT", "MACOSX_DEPLOYMENT_TARGET", "DEVELOPER_DIR", "ARCHFLAGS",
            "CCC_OVERRIDE_OPTIONS", "CLANG_CONFIG_FILE_SYSTEM_DIR", "CLANG_CONFIG_FILE_USER_DIR")}
        self.tools = json.dumps([identity(self.clang), env]).encode()
        self.split_identity = None

    def build(self, source, output, links, units=4, opt="-O0", stack=False, incremental=False, direct=None, thinlto=False):
        """units=1 is an uncached, unsplit reference with the same link inputs."""
        if not 1 <= units <= 64:
            raise ValueError("units must be in 1..64")
        if direct is None:
            direct = units > 1
        if thinlto and not direct:
            raise ValueError("--thinlto requires direct splitting")
        if direct and (units == 1 or incremental):
            raise ValueError("direct splitting requires 2..64 units without --incremental (use --external or --units 1 for --incremental)")
        tools = self.tools
        if not direct and units > 1:
            if not self.splitter:
                raise SystemExit("llvm-split が見つかりません。mise exec -- python3 で実行してください。")
            if self.split_identity is None:
                self.split_identity = json.dumps(identity(self.splitter)).encode()
            tools += self.split_identity
        source = Path(source).resolve(strict=True)
        output = Path(output).absolute()
        output.parent.mkdir(parents=True, exist_ok=True)
        flags = [opt, "-Wno-override-module", "-c", "-x", "ir"]
        key = digest(json.dumps([str(source), stack, units, opt, direct]).encode())
        directory = self.cache / key
        link_flags = []
        if thinlto:
            # Cache pre-link bitcode separately. The linker tracks imports and
            # owns its native code cache, independently of the reuse counter.
            directory = directory / "thin" / digest(tools)
            native = directory / "native"
            native.mkdir(parents=True, exist_ok=True)
            flags.append("-flto=thin")
            link_flags.append("-flto=thin")
            if sys.platform == "darwin":
                link_flags.extend(["-Xlinker", "-cache_path_lto", "-Xlinker", native])
            else:
                link_flags.extend(["-fuse-ld=lld", "-Xlinker", f"--thinlto-cache-dir={native}"])
        if units > 1:
            directory.mkdir(parents=True, exist_ok=True)
        stats = {"reused": 0}
        # Keep scratch files on the cache volume for atomic object publication.
        with TemporaryDirectory(dir=directory if units > 1 else output.parent) as name:
            work = Path(name)
            ir = work / ("units" if direct else "module.ll")
            args = [self.compiler, "compile", source, "-o", ir]
            if direct:
                args.extend(["--emit-units", str(units)])
            if stack:
                args.append("--di-stack")
            if incremental:
                args.append("--incremental")
            start = perf_counter_ns()
            p = subprocess.run(args, stderr=subprocess.PIPE, text=True)
            for line in p.stderr.splitlines():
                if line != f"wrote {ir}":
                    print(line, file=sys.stderr)
            p.check_returncode()
            front = perf_counter_ns()
            parts = [ir]
            if direct:
                parts = [ir / f"unit{i}.ll" for i in range(units)]
            elif units > 1:
                command(self.splitter, "-j", str(units), "-o", work / "part", ir)
                parts = [work / f"part{i}" for i in range(units)]
            split = perf_counter_ns()
            objects = []
            for index, part in enumerate(parts):
                obj = work / f"{index}.o"
                objects.append(obj)
                if units == 1:
                    command(self.clang, *flags, part, "-o", obj)
                    continue
                if compile_unit(self.clang, flags, tools, part, obj, directory):
                    stats["reused"] += 1
            compiled = perf_counter_ns()
            command(self.clang, opt, *link_flags, *objects, *links, "-o", output)
            end = perf_counter_ns()
        stats.update(front=front-start, split=split-front, objects=compiled-split,
                     link=end-compiled, total=end-start)
        return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("-o", required=True, type=Path)
    parser.add_argument("--compiler", default=ROOT / "target/release/naxus")
    parser.add_argument("--cache", default=".naxus/cache/objects-v1")
    parser.add_argument("--units", type=int, default=4, help="1 disables splitting and caching")
    parser.add_argument("-O", choices=["0", "2"], default="0")
    parser.add_argument("--di-stack", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--direct", action="store_true", default=None, help="split by class (default for 2..64 units)")
    mode.add_argument("--external", action="store_false", dest="direct", help="compare llvm-split instead")
    parser.add_argument("--thinlto", action="store_true", help="use ThinLTO with --direct")
    parser.add_argument("--incremental", action="store_true")
    parser.add_argument("--link", type=Path, action="append", help="link input, repeatable (default naxus_rt.c)")
    args = parser.parse_args()
    if args.direct is False and args.units == 1:
        parser.error("--external requires 2..64 units")
    builder = Builder(args.compiler, args.cache)
    try:
        stats = builder.build(args.source, args.o, args.link or [ROOT / "runtime/naxus_rt.c"],
                              args.units, "-O" + args.O, args.di_stack, args.incremental, args.direct, args.thinlto)
    except ValueError as error:
        parser.error(str(error))
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode or 1)
    print("bitcode" if args.thinlto else "objects", f"reused={stats.pop('reused')}/{args.units}",
          *(f"{key}={ns/1e6:.2f}ms" for key, ns in stats.items()))
