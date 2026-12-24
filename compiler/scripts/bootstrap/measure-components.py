"""Alternate the previous SDK, normal JS and the same JS with CDP observation."""
import argparse
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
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
from threading import Thread
from time import perf_counter_ns

HMR = runpy.run_path(str(Path(__file__).with_name("measure-hmr.py")))
DEBUG = runpy.run_path(str(Path(__file__).with_name("test-component-debug.py")))
ROUTING = HMR["ROUTING"]
MEASURE = Path(__file__).parent / "fixtures/site/measure.js"
CYCLE = """
window.cycles = n => {
  let create = 0, destroy = 0;
  for (let i = 0; i < n; i++) {
    const start = performance.now();
    nxDestroy(nxRoots.get("app"));
    nxRoots.delete("app");
    const split = performance.now();
    nxMount("app");
    const end = performance.now();
    create += end - split;
    destroy += split - start;
  }
  if (list().length !== 6 || nxRoots.size !== 1) throw Error("remount failed");
  return [create * 1000 / n, destroy * 1000 / n];
};
"""


def series(args, probes, report, runs=None):
    samples = {name: [] for name in probes}
    for i in range(args.warmup + (runs or args.runs)):
        order = list(probes)
        k = i // 2 % len(order)
        order = order[k:] + order[:k]
        for name in (reversed(order) if i % 2 else order):
            row = probes[name]()
            if i >= args.warmup:
                samples[name].append(row)
    report["raw"].update(samples)
    for name, rows in samples.items():
        values = {k: median(r[k] for r in rows) for k in rows[0] if isinstance(rows[0][k], (int, float))}
        report["medians"][name] = values
        print(name, values, flush=True)
    args.output.write_text(json.dumps(report, indent=2))


def builds(args, root, report):
    files = {"/": ("text/html", b'<link rel="icon" href="data:,">')}
    for label, flags in [("browser", []), ("debug", []), ("release", ["--release"]),
                         ("positions", ["--js-positions"])]:
        probes = {}
        for name, sdk in (("old", args.baseline), ("off", args.candidate)):
            example = "browser" if label == "browser" else "site"
            app = shutil.copytree(ROUTING["EXAMPLES"] / example, root / label / name / example,
                                  ignore=ROUTING["IGNORE"])
            probes[label + "-" + name] = lambda sdk=sdk, app=app: HMR["build"](sdk, app, flags)
        series(args, probes, report)
        if label == "browser":
            assert len({r["digest"] for k in probes for r in report["raw"][k]}) == 1
    for name in ("old", "off"):
        assert all(a["digest"] == b["digest"] == c["digest"] for a, b, c in
                   zip(*(report["raw"][label + "-" + name] for label in ("debug", "release", "positions"))))
        app = root / "release" / name / "site"
        body = (app / "out/release/main.mjs").read_bytes()
        page = (app / "index.html").read_text()
        for kind, module in [("paint", body), ("loop", body + MEASURE.read_bytes() + CYCLE.encode())]:
            path = "/?" + name + kind
            files[path] = ("text/html", page.replace("/out/debug/main.mjs", path + ".mjs").encode())
            files[path + ".mjs"] = ("text/javascript", module)
        # Additional cases keep the template and boot code checked by each
        # compiler. Only the repeated mount driver is appended by the fixture.
        wide = shutil.copytree(HMR["SITE"], root / name / "many", ignore=ROUTING["IGNORE"])
        template = wide / "app/app.html"
        badge = "<app-appearance></app-appearance>"
        template.write_text(template.read_text().replace(badge, badge * 33))
        sdk = args.baseline if name == "old" else args.candidate
        subprocess.run([sdk / "bin/naxus", "build", "--release"], cwd=wide, check=True, stdout=subprocess.PIPE)
        for kind, hosts, expected in [("two", ["app", "other"], 2), ("many", ["app"], 33)]:
            path = "/?" + name + kind
            markup = page.replace("/out/debug/main.mjs", path + ".mjs").replace("</body>", '<div id="other"></div></body>')
            source = body if kind == "two" else (wide / "out/release/main.mjs").read_bytes()
            drive = """
window.burst = n => {
  const hosts = HOSTS;
  const start = performance.now();
  for (let i = 0; i < n; i++) {
    for (const host of hosts) {
      nxDestroy(nxRoots.get(host));
      nxRoots.delete(host);
      nxMount(host);
    }
  }
  const elapsed = performance.now() - start;
  if (document.querySelectorAll("app-appearance").length !== EXPECTED) throw Error("wrong count");
  return elapsed * 1000 / n;
};
""".replace("HOSTS", json.dumps(hosts)).replace("EXPECTED", str(expected))
            files[path] = ("text/html", markup.encode())
            files[path + ".mjs"] = ("text/javascript", source + drive.encode())
    return files


def browser(stack, root, args, base, name, report):
    counts = [0, 0]

    def event(msg):
        if msg["method"] == "Runtime.bindingCalled":
            text = msg["params"]["payload"]
            if text != "ready":
                counts[0] += 1
                counts[1] += len(text.encode())

    ev, send = stack.enter_context(ROUTING["tab"](args.chrome, root / name, base + "/",
                                                  commands=True, on_event=event))
    report["chrome"] = send("Browser.getVersion")["result"]["product"]
    if name in ("on", "trace", "immediate"):
        source = (args.candidate / "lib/naxus-components.js").read_text()
        if name in ("trace", "immediate"):
            observer = (args.candidate / "lib/naxus-state.js").read_text()
            if name == "immediate":
                assert "packet.length >= 3000" in observer
                observer = observer.replace("packet.length >= 3000", "packet.length > 0")
            source = observer + source
        send("Runtime.enable")
        send("Runtime.addBinding", name="__naxusComponent")
        send("Page.addScriptToEvaluateOnNewDocument", source="((ORIGIN)=>{" + source + "})(" + json.dumps(base) + ")")
    url = base + ("/?old" if name == "old" else "/?off")

    def navigate(kind):
        prior = ev("performance.timeOrigin")
        send("Page.navigate", url=url + kind)
        condition = 'document.querySelectorAll("li").length === 6'
        if kind in ("forms", "store"):
            condition = '!!window.editBatch'
        ROUTING["until"](lambda: ev(f'performance.timeOrigin !== {prior} && {condition}'))

    def paint():
        navigate("paint")
        ms = ROUTING["until"](lambda: ev('performance.getEntriesByName("first-contentful-paint")[0]?.startTime'))
        return {"first_contentful_paint_ms": ms}

    def sample():
        row = {}
        for kind, n in (("search", 200), ("theme", 200), ("example", 200), ("mount", 30)):
            ev(f'sample("{kind}",{n}); void 0')
            us = ev("result")
            assert isinstance(us, (float, int)), us
            row[kind + "_us"] = us
        row["create_us"], row["destroy_us"] = ev("cycles(30)")
        return row

    def memory():
        ev("document.body.offsetHeight")
        send("HeapProfiler.collectGarbage")
        return dict(send("Memory.getDOMCounters")["result"], heap=send("Runtime.getHeapUsage")["result"]["usedSize"])

    def burst():
        return {"remount_us": ev("burst(5)")}

    def visit():
        ev('sample("visit", 1);void 0')
        elapsed = ev("result")
        assert isinstance(elapsed, (float, int)), elapsed
        return {"round_trip_us": elapsed}

    def edits(kind, n):
        before = counts.copy()
        if kind == "search":
            ev(f'sample("search",{n}); void 0')
        else:
            ev(f'editBatch("{kind}",{n}); void 0')
        us = ev("result")
        assert isinstance(us, (float, int)), us
        return {"us": us, "packets": counts[0] - before[0], "bytes": counts[1] - before[1]}

    return navigate, paint, sample, memory, counts, burst, visit, edits


def transport(args, root, report):
    # Measure the actual debugger process separately from renderer timings.
    app = DEBUG["HMR"]["fixture"](root / "transport", "site")
    entry = app / "main.nx"
    entry.write_text(entry.read_text().replace("return 0.0;", 'this.ui.unmount("unused"); return 0.0;'))
    local = DEBUG["HMR"]["instrument"](args.candidate, root / "transport",
                                      'window.remount=()=>{nxUnmount("app");nxMount("app")};')
    with DEBUG["session"](local, app) as (c, page, _):
        DEBUG["dom"](page, "6/1")
        DEBUG["tree"](c, 5)
        pid = c.proc.pid
        rss = []
        for i in range(8):
            DEBUG["dom"](page, "6/1", "repeat")
            DEBUG["tree"](c, 5, 10 + 2200 * (i + 1))
            rss.append(int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid)])))
        report["debug_rss_kib"] = rss
        for cmd in ("components", "componentHistory"):
            rows = []
            for i in range(args.runs + args.warmup):
                start = perf_counter_ns()
                reply = c.call(cmd)
                us = (perf_counter_ns() - start) / 1000
                assert reply["complete"]
                if i >= args.warmup:
                    rows.append(us)
            report["raw"][cmd] = rows
            report["medians"][cmd] = {"round_trip_us": median(rows)}
        print("debug RSS KiB", rss, flush=True)


def measure(args):
    args.baseline = args.baseline.resolve()
    args.candidate = args.candidate.resolve()
    report = dict(platform=platform.platform(), warmup=args.warmup, runs=args.runs, raw={}, medians={},
                  compilers=[hashlib.sha256((sdk / "bin/naxus-compiler").read_bytes()).hexdigest()
                             for sdk in (args.baseline, args.candidate)])
    with TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), ROUTING["Fixture"]) as server:
        root = Path(tmp)
        server.files = builds(args, root, report)
        if args.state:
            import state_measure
            state_measure.fixtures(args, root, server.files, report, ROUTING)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with ExitStack() as stack:
                tabs = {key: browser(stack, root, args, "http://127.0.0.1:" + str(server.server_port), key, report)
                        for key in (("old", "off", "on", "trace") if args.state else ("old", "off", "on"))}
                series(args, {"paint-" + k: t[1] for k, t in tabs.items()}, report, min(args.runs, 42))
                for t in tabs.values():
                    t[0]("loop")
                    t[2]()
                report["before"] = {k: t[3]() for k, t in tabs.items()}
                series(args, {"runtime-" + k: t[2] for k, t in tabs.items()}, report)
                report["after"] = {k: t[3]() for k, t in tabs.items()}
                report["packets_and_payload_bytes"] = {k: t[4].copy() for k, t in tabs.items()}
                assert tabs["on"][4][0] == (min(args.runs, 42) + args.warmup + 1) * 10 + (args.runs + args.warmup + 1) * 1200
                assert not tabs["off"][4][0] and not tabs["old"][4][0]
                # Two history mutations per round. Stay below the Chrome limit.
                series(args, {"visit-" + k: t[6] for k, t in tabs.items()}, report, min(args.runs, 24))
                for case, size in [("two", 10), ("many", 37)]:
                    for t in tabs.values():
                        t[0](case)
                        t[5]()
                    mark = tabs["on"][4][0]
                    series(args, {case + "-" + k: t[5] for k, t in tabs.items()}, report, min(args.runs, 60))
                    assert tabs["on"][4][0] - mark == (min(args.runs, 60) + args.warmup) * 5 * 4 * size
                if args.state:
                    base = "http://127.0.0.1:" + str(server.server_port)
                    state_measure.compare(args, root, report, stack, tabs, base, browser, series)
        finally:
            server.shutdown()
            thread.join()
        if args.state:
            state_measure.transport(args, root, report, DEBUG, series)
            state_measure.deltas(report)
        else:
            transport(args, root, report)
    args.output.write_text(json.dumps(report, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--chrome", default=os.environ.get("CHROME") or HMR["CHROME"])
    parser.add_argument("--runs", type=int, default=120)
    parser.add_argument("--warmup", type=int, default=10)
    parser.add_argument("--state", action="store_true", help="also measure Store traces and per-event transport")
    measure(parser.parse_args())
