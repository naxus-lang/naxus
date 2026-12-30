"""Build native code with class-based splitting. Use --external to compare llvm-split."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

ROOT = Path(__file__).resolve().parents[1]


# The split helper also works with installed SDKs, without the Rust sources.
# scripts/architecture/test-jobs.py checks this bound against the compiled CLI.
MAX_PARSE_JOBS = 64


def validate_jobs(jobs, parse_jobs):
    if not 1 <= jobs <= 64:
        raise ValueError("jobs must be in 1..64")
    if not 1 <= parse_jobs <= MAX_PARSE_JOBS:
        raise ValueError(f"parse-jobs must be in 1..{MAX_PARSE_JOBS}")


def runtime_links(parts):
    """Resolve direct IR dependencies plus references between C objects."""
    names = set()
    operations = set()
    codecs = False
    for part in parts:
        text = part.read_text()
        for call in re.finditer(r"\bcall [^@\n]*@nx_io_(open_text|write_text|decode|encode)\(([^)]*)", text):
            slot = 2 if call[1] in ("write_text", "decode") else 1
            args = call[2].split(",")
            if len(args) <= slot or args[slot].strip() != "i64 0":
                codecs = True
        names.update(re.findall(r"^declare [^@\n]*@([a-zA-Z0-9_]+)\(", text, re.M))
        if "@nx_async_cmd(" in text:
            # Keep all drivers for a non-constant opcode or an unknown ABI.
            for line in text.splitlines():
                if "@nx_async_cmd(" not in line or line.startswith("declare "):
                    continue
                op = re.search(r"@nx_async_cmd\([^,]+, i32 (\d+),", line)
                operations.add(int(op[1]) if op else None)
    required = set()
    web = "nx_web_serve" in names
    if any(n.startswith("nx_sse_") for n in names):
        required.add("sse")
    ws = any(n.startswith("nx_ws_") for n in names)
    if ws:
        required.update(("ws", "digest_openssl"))
    binary = "nx_ws_bytes" in names or "nx_ws_send_bytes" in names
    if binary:
        required.add("list")
    if web:
        required.update(("web", "map", "core"))
    for name in names:
        if name in ("nx_rx_step","nx_rx_reset"):
            required.add("rx_pool")
            continue
        if name.startswith("nx_rx_"):
            required.add("reactive")
            continue
        if name.startswith("nx_async_"):
            required.update(("async", "core"))
            continue
        if name.startswith("naxus_threads_"):
            required.add("threads")
            continue
        if name.startswith("nx_sys_"):
            unit = name.split("_", 3)[2]
            if unit not in ("child", "entries", "environment", "temporary", "lines", "transfer", "words",
                            "batch", "verified", "jobs", "clock", "metadata", "streams", "scratch",
                            "pipes", "loopback", "capture", "interrupt"):
                raise ValueError(f"unrecognized standard call: {name}")
            required.add(unit)
            if unit in ("pipes", "loopback", "capture"):
                required.add("interrupt")
            required.add("rt" if unit == "scratch" else "core")
        if name.startswith("nx_llvm_"):
            required.add("llvm")
        if name.startswith("nx_sha256_"):
            required.update(("sha256", "core"))
        if name == "nx_path_kind":
            required.update(("file_kind", "core"))
            continue
        if name.startswith("nx_bootstrap_"):
            required.add("bootstrap")
        if name.startswith("nx_path_"):
            required.update(("path", "core"))
        if name.startswith("nx_process_"):
            required.update(("process", "core"))
        if name.startswith("nx_io_"):
            required.update(("io", "core"))
        if not name.startswith("naxus_"):
            continue
        family = name[6:].split("_", 1)[0]
        required.update({
            "json": ("json","list","map","rt"),
            "http": ("http","map","core"),
            "list": ("list","core"),
            "map": ("map",), "kv": ("kv",),
            "pool": ("memory",), "arena": ("memory",),
            "region": ("memory",), "frame": ("memory",),
            "decimal": ("rt",),
            "print": ("console",), "console": ("console",), "report": ("console",)
        }.get(family, ("core",)))
    network = bool(names & {"nx_async_net", "nx_async_tls"})
    if network:
        required.add("list")
    if "rt" in required:
        required.difference_update(("core", "console"))
    if codecs:
        required.update(("io", "utf16le_iconv", "utf16be_iconv", "cp932_iconv"))
    paths = [ROOT / "runtime" / f"naxus_{name}.c" for name in sorted(required)]
    if codecs:
        paths.append("-DNX_LEGACY_CODECS")
        if sys.platform == "darwin":
            paths.append("-liconv")
    if "async" in required:
        paths.append("-DNX_ASYNC_EVENTS")
        if operations and operations <= set(range(1,22)) | {34,35,99}:
            if not operations.intersection((34,35)):
                paths.append("-DNX_NO_REACTIVE")
            if 4 not in operations:
                paths.append("-DNX_ASYNC_LINES=0")
            if not network and not operations.intersection((2,3,4)):
                paths.append("-DNX_ASYNC_FILES=0")
            if not network and not operations.intersection((5,6)):
                paths.append("-DNX_ASYNC_SOCKETS=0")
    if network:
        paths.append("-DNX_ASYNC_NET")
    server_tls = "nx_web_tls" in names
    if server_tls:
        paths.append("-DNX_WEB_TLS")
    if "nx_async_tls" in names or ws or server_tls:
        if "nx_async_tls" in names:
            paths.append("-DNX_ASYNC_TLS")
        prefix = os.environ.get("OPENSSL_DIR")
        if not prefix and sys.platform == "darwin":
            prefix = next((p for p in ("/opt/homebrew/opt/openssl@3", "/usr/local/opt/openssl@3")
                           if Path(p).is_dir()), None)
        if prefix:
            paths.extend(["-I"+prefix+"/include", "-L"+prefix+"/lib"])
        if "nx_async_tls" in names or server_tls:
            paths.append("-lssl")
        paths.append("-lcrypto")
    if binary:
        paths.append("-DNX_WS_BINARY")
    if web:
        paths.append("-DNX_WEB")
        paths.append(ROOT / "runtime/naxus_switch.S")
    if web or "threads" in required or "async" in required:
        paths.append("-pthread")
    pool = any(n.startswith("nxpq_") for n in names)
    if pool:
        if not web:
            raise ValueError("The asynchronous PostgreSQL package needs a web request context")
        paths.extend(["-DNX_WEB_POOL", ROOT / "packages/@naxus/orm/async/pool.c"])
    if pool or any(n.startswith("PQ") for n in names):
        def pg_config(option):
            return subprocess.check_output(["pg_config", option], text=True).strip()
        paths.extend(["-I" + pg_config("--includedir"), "-L" + pg_config("--libdir"), "-lpq"])
    return paths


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


def compile_unit(clang, flags, tools, part, obj, directory, trace=False):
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
    extra = [f"-ftime-trace={obj.with_suffix('.json')}"] if trace else []
    result = subprocess.run([clang, *flags, *extra, part, "-o", obj], capture_output=True)
    if result.returncode:
        raise subprocess.CalledProcessError(result.returncode, result.args, result.stdout, result.stderr)
    if result.stderr:
        obj.with_suffix(".warnings").write_bytes(result.stderr)
    temp = obj.with_suffix(".publish")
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

    def build(self, source, output, links, units=4, opt="-O0", stack=False, incremental=False, direct=None, thinlto=False, jobs=1, parse_jobs=1, partition="hash", profile=False, cache_runtime=False, no_extern=False):
        """units=1 is an uncached, unsplit reference with the same link inputs."""
        validate_jobs(jobs, parse_jobs)
        if incremental and parse_jobs != 1:
            raise ValueError("--parse-jobs requires a non-incremental frontend")
        if not 1 <= units <= 64:
            raise ValueError("units must be in 1..64")
        if direct is None:
            direct = units > 1
        if partition not in ("hash", "di", "calls") or (partition != "hash" and not direct):
            raise ValueError("graph partitioning requires direct splitting")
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
        if partition != "hash":
            directory = directory / partition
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
            if parse_jobs > 1 or (profile and not incremental):
                args.extend(["--parse-jobs", str(parse_jobs)])
            if partition != "hash":
                args.extend(["--partition", partition])
            if profile:
                args.append("--timings")
            if no_extern:
                args.append("--no-extern")
            if stack:
                args.append("--di-stack")
            if incremental:
                args.append("--incremental")
            start = perf_counter_ns()
            p = subprocess.run(args, stderr=subprocess.PIPE, text=True)
            for line in p.stderr.splitlines():
                if profile and line.startswith("timing "):
                    _, stage, us, _ = line.split()
                    stats["nx_" + stage] = int(us) * 1000
                elif line != f"wrote {ir}":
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
            objects = [work / f"{i}.o" for i in range(len(parts))]

            def compile_one(index):
                if units == 1:
                    extra = [f"-ftime-trace={objects[index].with_suffix('.json')}"] if profile else []
                    command(self.clang, *flags, *extra, parts[index], "-o", objects[index])
                    return False
                return compile_unit(self.clang, flags, tools, parts[index], objects[index], directory, profile)

            # map yields in input order, including failures. Wait before removing work.
            try:
                if jobs == 1 or units == 1:
                    stats["reused"] = sum(map(compile_one, range(units)))
                else:
                    with ThreadPoolExecutor(max_workers=min(jobs, units)) as pool:
                        stats["reused"] = sum(pool.map(compile_one, range(units)))
            except subprocess.CalledProcessError as exc:
                if exc.stderr:
                    sys.stderr.buffer.write(exc.stderr)
                raise
            for obj in objects:
                warnings = obj.with_suffix(".warnings")
                if warnings.exists():
                    sys.stderr.buffer.write(warnings.read_bytes())
            if no_extern:
                if thinlto:
                    raise ValueError("--no-extern requires native objects")
                # Resolve unit-local imports before checking backend helpers.
                combined = work / "combined.o"
                command("ld", "-r", *objects, "-o", combined)
                undefined = subprocess.check_output(["nm", "-u", combined], text=True)
                if undefined.strip():
                    raise ValueError("禁止された機械語の外部参照: " + undefined)
            if links is None:
                links = runtime_links(parts if direct else [ir])
                if sys.platform == "darwin":
                    link_flags.append("-Wl,-dead_strip")
                else:
                    link_flags.append("-Wl,--gc-sections")
            if cache_runtime:
                # Hash exactly what Clang compiles, including expanded headers.
                links = list(links)
                runtime_cache = self.cache / "runtime"
                runtime_cache.mkdir(parents=True, exist_ok=True)
                for i, link in enumerate(links):
                    path = Path(link)
                    if path.suffix != ".c" or path.resolve().parent != ROOT / "runtime":
                        continue
                    part = work / f"runtime{i}.i"
                    obj = work / (path.stem + ".o")
                    target = [opt, "-ffunction-sections", "-fdata-sections"] + (["-flto=thin"] if thinlto else [])
                    target.extend(flag for flag in links if isinstance(flag,str) and flag.startswith(("-DNX_", "-I")))
                    command(self.clang, *target, "-E", path, "-o", part)
                    compile_unit(self.clang, [*target, "-c", "-x", "cpp-output"], self.tools, part, obj, runtime_cache)
                    links[i] = obj
            compiled = perf_counter_ns()
            command(self.clang, opt, *link_flags, *objects, *links, "-o", output)
            end = perf_counter_ns()
            if profile:
                stats.update(optimizer=0, codegen=0)
                for trace in work.glob("*.json"):
                    for event in json.loads(trace.read_text())["traceEvents"]:
                        key = {"Total Optimizer": "optimizer", "Total CodeGenPasses": "codegen"}.get(event["name"])
                        if key:
                            stats[key] += event["dur"] * 1000
        stats.update(front=front-start, split=split-front, objects=compiled-split,
                     link=end-compiled, total=end-start)
        return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("-o", required=True, type=Path)
    parser.add_argument("--compiler", default=ROOT / "target/release/naxus")
    parser.add_argument("--cache", default=".naxus/cache/objects-v1")
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--parse-jobs", type=int, default=1)
    parser.add_argument("--partition", choices=["hash", "di", "calls"], default="hash")
    parser.add_argument("--cache-runtime", action="store_true")
    parser.add_argument("--profile", action="store_true")
    parser.add_argument("--units", type=int, default=4, help="1 disables splitting and caching")
    parser.add_argument("-O", choices=["0", "2"], default="0")
    parser.add_argument("--di-stack", action="store_true")
    parser.add_argument("--no-extern", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--direct", action="store_true", default=None, help="split by class (default for 2..64 units)")
    mode.add_argument("--external", action="store_false", dest="direct", help="compare llvm-split instead")
    parser.add_argument("--thinlto", action="store_true", help="use ThinLTO with --direct")
    parser.add_argument("--incremental", action="store_true")
    parser.add_argument("--link", type=Path, action="append", help="link input, repeatable (default: automatic runtime)")
    args = parser.parse_args()
    if args.direct is False and args.units == 1:
        parser.error("--external requires 2..64 units")
    builder = Builder(args.compiler, args.cache)
    try:
        stats = builder.build(args.source, args.o, args.link,
                              args.units, "-O" + args.O, args.di_stack, args.incremental, args.direct, args.thinlto,
                              args.jobs, args.parse_jobs, args.partition, args.profile, args.cache_runtime or args.link is None, args.no_extern)
    except ValueError as error:
        parser.error(str(error))
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode or 1)
    print("bitcode" if args.thinlto else "objects", f"reused={stats.pop('reused')}/{args.units}",
          *(f"{key}={ns/1e6:.2f}ms" for key, ns in stats.items()))
