"""Compare save to visible DOM in persistent Chrome tabs. Build samples run separately."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import platform
import runpy
import shutil
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
import time

ROUTING = runpy.run_path(str(Path(__file__).with_name("test-routing.py")))
SITE = ROUTING["EXAMPLES"] / "site"
TITLE = 'document.querySelector("h1")?.textContent'
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def edit(app):
    file = app / "features/home/home.html"
    text = file.read_text()
    before, after = "ドキュメント", "記事一覧"
    if after in text:
        before, after = after, before
    assert text.count(before) == 1
    return file, text.replace(before, after), after


def session(stack, root, sdk, mode, chrome):
    app = shutil.copytree(SITE, root / "site", ignore=ROUTING["IGNORE"])
    url = stack.enter_context(ROUTING["serve"](sdk, app, debugger=mode == "candidate"))
    sizes = []

    def event(msg):
        if msg["method"] == "Network.loadingFinished":
            sizes.append(msg["params"]["encodedDataLength"])

    ev, send = stack.enter_context(ROUTING["tab"](chrome, root / "profile", url,
                                                  commands=True, on_event=event))
    ROUTING["until"](lambda: ev(TITLE) == "ドキュメント")
    send("Network.enable")

    def sample():
        file, text, after = edit(app)
        loads = ev("Number(sessionStorage.loads)")
        sizes.clear()
        start = time.perf_counter_ns()
        file.write_text(text)
        while ev(TITLE) != after:
            if time.perf_counter_ns() - start > 10_000_000_000:
                raise AssertionError((root / "dev.log").read_text())
            time.sleep(.002)
        elapsed = (time.perf_counter_ns() - start) / 1e6
        count = ev("Number(sessionStorage.loads)")
        assert count == loads + int(mode != "hmr"), (loads, count, mode)
        return {"save_dom_ms": elapsed, "response_bytes": sum(sizes), "loads": count}

    def memory():
        send("HeapProfiler.collectGarbage")
        return dict(send("Memory.getDOMCounters")["result"],
                    heap_bytes=send("Runtime.getHeapUsage")["result"]["usedSize"])

    return sample, memory


def build(sdk, app, flags):
    if app.name != "browser":
        file, text, _ = edit(app)
        file.write_text(text)
    start = time.perf_counter_ns()
    subprocess.run([sdk / "bin/naxus-compiler", "build", *flags],
                   stdout=subprocess.DEVNULL, cwd=app, check=True)
    elapsed = (time.perf_counter_ns() - start) / 1e6
    profile = "release" if "--release" in flags else "debug"
    js = (app / "out" / profile / "main.mjs").read_bytes()
    return {"compiler_ms": elapsed, "js_bytes": len(js), "digest": hashlib.sha256(js).hexdigest()}


def measure(args, root):
    versions = {"baseline": args.baseline.resolve()}
    if args.candidate:
        versions["candidate"] = args.candidate.resolve()
    cases = versions.copy()
    if args.candidate:
        cases["hmr"] = versions["candidate"]
    report = dict(platform=platform.platform(), warmup=args.warmup, runs=args.runs,
                  sdks={k: {t: hashlib.sha256((v / "bin" / t).read_bytes()).hexdigest()
                            for t in ("naxus-compiler", "naxus-dev")} for k, v in versions.items()},
                  samples={}, memory={})

    def series(probes, browser=False):
        for key in probes:
            report["samples"][key] = []
        for i in range(args.warmup + args.runs):
            order = list(probes)
            # Rotate after each pair so three modes spend equal time in
            # the middle. Vary the save phase against the polling interval.
            offset = (i // 2) % len(order)
            order = order[offset:] + order[:offset]
            for key in (reversed(order) if i % 2 else order):
                if browser:
                    time.sleep(((i * 47) % 150) / 1000)
                row = probes[key]()
                if i >= args.warmup:
                    report["samples"][key].append(row)

    builds = {}
    for name, sdk in versions.items():
        for kind, flags in [("build", ["--js-positions"]), ("release", ["--release"]), ("browser", [])]:
            source = ROUTING["EXAMPLES"] / "browser" if kind == "browser" else SITE
            app = shutil.copytree(source, root / name / kind, ignore=ROUTING["IGNORE"])
            builds[kind + "-" + name] = lambda sdk=sdk, app=app, flags=flags: build(sdk, app, flags)
    series(builds)
    samples = report["samples"]
    for name in versions:
        for debug, release in zip(samples["build-" + name], samples["release-" + name]):
            assert debug["digest"] == release["digest"]
    if args.candidate:
        assert samples["browser-baseline"][0]["digest"] == samples["browser-candidate"][0]["digest"]
    with ExitStack() as stack:
        tabs = {k: session(stack, root / k, sdk, k, args.chrome)
                for k, sdk in cases.items()}
        report["memory"]["before"] = {k: memory() for k, (_, memory) in tabs.items()}
        series({k: sample for k, (sample, _) in tabs.items()}, browser=True)
        report["memory"]["after"] = {k: memory() for k, (_, memory) in tabs.items()}
    report["median"] = {k: {field: median(s[field] for s in rows) for field in rows[0]
                             if field not in ("loads", "digest")} for k, rows in report["samples"].items()}
    args.out.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report["median"], indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--chrome", default=os.environ.get("CHROME") or CHROME)
    parser.add_argument("--warmup", type=int, default=5)
    parser.add_argument("--runs", type=int, default=21)
    with TemporaryDirectory() as tmp:
        measure(parser.parse_args(), Path(tmp))
