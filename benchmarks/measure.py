"""Collect paired samples, keeping profiling out of timed builds and runs."""
import os
import re
import subprocess
import sys
from pathlib import Path
from time import perf_counter_ns

from adapter import HERE, digest, native_links, run

# Iterations per timed batch, expected return value of the generated function.
NATIVE = {"async-immediate": (10000, 42), "async-yield": (10000, 42),
          "async-staggered": (1000, 42), "async-waiting": (1000, 42), "async-discard": (1000, 1),
          "bench": (10000, 50005000), "compiler-mini": (10000, 0),
          "article": (1000, 200), "allocators": (1000, 0)}


def require(ok, detail):
    if not ok:
        raise RuntimeError(str(detail))


def number(text, field):
    m = re.search(r"\b" + field + r"=(\d+)\b", text)
    require(m, f"missing {field}: {text}")
    return int(m[1])


def paired(items, count, action):
    for i in range(count + 2):
        for item in items if i % 2 == 0 else items[::-1]:
            values = action(item, i)
            if i >= 2:
                for key, value in values.items():
                    item.samples.setdefault(key, []).append(value)


class Case:
    def __init__(self, build, work, main, tools):
        self.compiler, self.root, _ = build
        work.mkdir()
        self.work, self.tools, self.main = work, tools, main
        self.ir = work / "app.ll"
        self.obj = work / "app.o"
        self.exe = work / "app"
        self.samples, self.details = {}, {}

    def save(self, **values):
        self.samples.update({k: [v] for k, v in values.items()})

    def command(self, mode):
        if mode == "check":
            return [self.compiler, "check", self.main, "--timings"]
        flags = [] if mode == "full" else ["--incremental"]
        return [self.compiler, "compile", self.main, "--timings", *flags, "-o", self.ir]

    def timed(self, cmd, metric):
        start = perf_counter_ns()
        p = run(cmd, self.work)
        elapsed = (perf_counter_ns() - start) / 1e6
        return {metric: elapsed}, p.stderr

    def compile(self, mode):
        values, log = self.timed(self.command(mode), mode + "_ms")
        if mode == "hit":
            require("cache hit" in log, log)
        if mode == "cold":
            require("cache miss" in log and "reused=0 " in log, log)
        if mode == "edit":
            require("cache miss" in log and "parsed=1 " in log, log)
        phases = re.findall(r"^timing (\w+) (\d+) us", log, re.M)
        require(any(k == "total" for k, _ in phases), log)
        values.update({f"{mode}.{k}_ms": int(v)/1000 for k, v in phases})
        return values

    def rss(self, cmd):
        p = run([self.tools / "rss", *cmd], self.work, stdout=subprocess.DEVNULL)
        return number(p.stderr, "rss_bytes")

    def executable(self, cc, name):
        # Measure one continuous wall-clock interval. Do not sum independent medians.
        start = perf_counter_ns()
        run([self.compiler, "compile", self.main, "-o", self.ir], self.work)
        links = native_links(self.root, self.ir)
        if name == "cqrs-strict" and "-lpq" not in links:
            links += ["-L" + run(["pg_config", "--libdir"]).stdout.strip(), "-lpq"]
        run([cc, "-Wno-override-module", "-O2", self.ir, *links, "-o", self.exe], self.work)
        elapsed = (perf_counter_ns() - start) / 1e6
        require(os.access(self.exe, os.X_OK), "missing executable")
        return {"build_ms": elapsed}

    def prepare(self, cc, case):
        run(["llvm-as", self.ir, "-o", os.devnull])
        self.cc = [cc, "-O2", "-Wno-override-module"]
        self.links = native_links(self.root, self.ir)
        self.libs = []
        for link in self.links:
            if isinstance(link, Path):
                obj = self.work / (link.stem + ".o")
                run([*self.cc, "-c", link, "-o", obj])
                self.libs.append(obj)
            else:
                self.libs.append(link)
        self.count, self.expected = NATIVE[case]
        self.details["iterations"] = self.count

    def object(self):
        return self.timed([*self.cc, "-c", self.ir, "-o", self.obj], "object_ms")[0]

    def link(self):
        return self.timed([*self.cc, self.obj, *self.libs, "-o", self.exe], "link_ms")[0]

    def inspect(self):
        self.save(object_bytes=self.obj.stat().st_size, binary_bytes=self.exe.stat().st_size)
        self.details["undefined"] = sorted(run(["llvm-nm", "-u", "-j", self.obj]).stdout.split())
        if sys.platform == "darwin":
            lines = run(["otool", "-L", self.exe]).stdout.splitlines()[1:]
            deps = [line.split()[0] for line in lines]
        else:
            deps = re.findall(r"NEEDED.*?\[(.*?)\]", run(["llvm-readelf", "-d", self.exe]).stdout)
        self.details["libraries"] = sorted(deps)
        # .su reports individual frames, not stack high-water usage.
        run([*self.cc, "-c", "-fstack-usage", self.ir, "-o", self.work / "stack.o"])
        su = self.work / "stack.su"
        if su.exists():
            frames = [int(line.split("\t")[1]) for line in su.read_text().splitlines() if "\t" in line]
            if frames:
                self.save(max_frame_bytes=max(frames))
        text = self.ir.read_text()
        require(text.count("define i32 @main()") == 1, "unexpected entry ABI")
        text = text.replace("define i32 @main()", "define i32 @unused_main()")
        ir = self.work / "driver.ll"
        ir.write_text(text)
        self.driver = self.work / "driver"
        run([*self.cc, ir, HERE / "driver.c", *self.libs, "-o", self.driver])
        self.args = [self.driver, str(self.count), str(self.expected)]
        # Check actual stdout on a separate untimed run.
        p = run([self.driver, "1", str(self.expected)], self.work)
        self.details["output"] = p.stdout
        app = subprocess.run([self.exe], cwd=self.work, capture_output=True, text=True, timeout=60)
        require(app.returncode == self.expected % 256 and p.stdout == app.stdout * 101,
                f"entry/driver mismatch: {app}")
        profile = self.work / "profile"
        ir.write_text(re.sub(r"@(malloc|calloc|aligned_alloc|free|realloc)\(", r"@tracked_\1(", text))
        run([*self.cc, ir, HERE / "driver.c", *self.links, "-include",
             self.tools / "track-alloc.h", "-DNX_ALLOC_PROFILE", self.tools / "track-alloc.c",
             "-o", profile])
        p = run([profile, *self.args[1:]], self.work, stdout=subprocess.DEVNULL)
        require("remaining=0 live=0" in p.stderr, p.stderr)
        self.save(allocations=number(p.stderr, "allocations"),
                  allocated_bytes=number(p.stderr, "bytes"), heap_peak_bytes=number(p.stderr, "peak"))

    def process(self):
        start = perf_counter_ns()
        app = subprocess.run([self.exe], cwd=self.work, stdout=subprocess.DEVNULL,
                             stderr=subprocess.PIPE, timeout=60)
        elapsed = (perf_counter_ns() - start) / 1e6
        require(app.returncode == self.expected % 256, app.stderr)
        return {"process_ms": elapsed}

    def runtime(self):
        p = run(self.args, self.work, stdout=subprocess.DEVNULL)
        return {"runtime_ms": number(p.stderr, "elapsed_ns") / 1e6}




def measure(repo, temp, cases, builds, runs, cc, steps):
    tools = temp / "tools"
    tools.mkdir()
    run([cc, "-O2", HERE / "rss.c", "-o", tools / "rss"])
    for name in ("track-alloc.c", "track-alloc.h"):
        (tools / name).write_bytes((repo / "scripts" / name).read_bytes())
    for name, leaf in cases.items():
        print("Measuring", name, flush=True)
        main = leaf.parent / "main.nx"
        items = [Case(build, temp / f"{label}-{name}", main, tools)
                 for label, build in builds.items()]
        paired(items, runs, lambda c, i: c.executable(cc, name))
        for c in items:
            c.save(build_bytes=c.exe.stat().st_size)
            if name.startswith("di-"):
                size = int(name.split("-")[1])
                shared = int(leaf.name == "shared.nx")
                nodes = size - shared
                expected = nodes*(nodes-1)//2 + nodes*steps*(steps+1)//2
                expected += shared * (nodes - (nodes + 2)//4)
                result = subprocess.run([c.exe], cwd=c.work, capture_output=True, timeout=60)
                require(result.returncode == expected % 256, f"{name}: {result.returncode}")
            elif name in NATIVE:
                c.expected = NATIVE[name][1]
                c.process()
        for mode in ("check", "full"):
            paired(items, runs, lambda c, i: c.compile(mode))
        paired(items, min(5, runs), lambda c, i: {"compiler_rss_bytes": c.rss(c.command("full"))})
        for c in items:
            c.save(ir_bytes=c.ir.stat().st_size)
            c.details["ir_sha256"] = digest(c.ir)
        if name in NATIVE:
            for c in items:
                c.prepare(cc, name)
            paired(items, runs, lambda c, i: c.object())
            paired(items, runs, lambda c, i: c.link())
            for c in items:
                c.inspect()
            paired(items, runs, lambda c, i: c.process())
            paired(items, runs, lambda c, i: c.runtime())
            paired(items, min(5, runs), lambda c, i: {"runtime_rss_bytes": c.rss(c.args)})
        for c in items:
            c.compile("cold")
        paired(items, runs, lambda c, i: c.compile("hit"))
        for c in items:
            require(digest(c.ir) == c.details["ir_sha256"], "cache output differs from full IR")
        original = leaf.read_text()
        token = "let value = " if name.startswith("di-") else ("let s = " if name == "bench" else "return ")
        # Change a numeric expression, not just the file timestamp.
        def edit(c, i):
            changed, n = re.subn(re.escape(token) + r"(\d+\.0);",
                                 lambda m: f"{token}{100000+i}.0;", original, count=1)
            require(n == 1, f"missing editable expression in {leaf}")
            leaf.write_text(changed)
            values = c.compile("edit")
            require(digest(c.ir) != c.details["ir_sha256"], "edit did not change IR")
            return values
        paired(items, runs, edit)
        leaf.write_text(original)
        for label, c in zip(builds, items):
            builds[label][2].setdefault("cases", {})[name] = {
                "samples": c.samples, "details": c.details}
