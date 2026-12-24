"""Local comparison, with unchanged application modules. Save raw results outside the repository."""
import argparse
import json
from pathlib import Path
import platform
import runpy
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from js_browser import cli

TEST = runpy.run_path(str(Path(__file__).with_name("test-hydration.py")))
# Keep FCP independent of the application's connection time. Include module
# fetch in "ready", exclude the chosen wait from "import". No DOM emulation.
BROWSER = """<script>
window.stats={};
window.addEventListener("unhandledrejection", e => stats.error=String(e.reason));
window.addEventListener("error", e => stats.error=e.message);
window.addEventListener("DOMContentLoaded", () => {
  stats.dom=performance.now();
  setTimeout(async () => {
    const start=performance.now();
    await import("/main.mjs");
    stats.ready=performance.now();
    stats.import=stats.ready-start;
    const search=document.querySelector("input");
    const result=document.querySelector("p");
    const observer=new MutationObserver(() => {
      stats.search=performance.now()-edited;
      observer.disconnect();
    });
    observer.observe(result,{characterData:true,subtree:true});
    const edited=performance.now();
    search.value="大阪";
    search.dispatchEvent(new Event("input"));
    queueMicrotask(() => {
      const box=document.querySelector("form input");
      window.attached=!!box.form.nxGroup;
      const save=document.querySelector("app-comments");
      const observe=new MutationObserver(() => {
        if (save.querySelector("p")?.textContent!=="保存済み 東京") return;
        stats.save=performance.now()-changed;
        observe.disconnect();
      });
      observe.observe(save,{characterData:true,subtree:true,childList:true});
      const changed=performance.now();
      box.value="東京";
      box.dispatchEvent(new Event("input",{bubbles:true}));
      document.querySelector("form").requestSubmit();
    });
  },100);
});
</script>""".encode()


def native_time(sdk, root, size, runs):
    native = root / "native"
    # Two counts in the same executable. Both paths launch a process, parse
    # an argument and print one checksum. Alternate the order of each pair.
    (native / "main.nx").write_text("""import { ServerViews } from './server-views.nx';
import { Process } from '@naxus/process/process';
class App {
  constructor(private views: ServerViews, private process: Process) {}
  run() {
    let args = this.process.args();
    let n = 100;
    if (args[0] == "large") { n = 2100; }
    let total = 0;
    for (let i = 0; i < n; i = i + 1) {
      total = total + this.views.renderArticleRoute("", "").length();
    }
    console.log(total);
    return 0.0;
  }
}""")
    cli(sdk, native, "build", "--release")
    samples = []
    for j in range(-2, runs):
        pair = {}
        for mode in (("small", "large") if j % 2 else ("large", "small")):
            start = perf_counter_ns()
            count = int(subprocess.check_output([native / "out/release/render", mode]))
            pair[mode] = perf_counter_ns() - start
            assert count == size * (2100 if mode == "large" else 100), count
        if j >= 0:
            samples.append(pair)
    return samples


def compare(sdk, root, runs):
    js, csr, html, _ = TEST["compile_example"](sdk, root, True)
    samples = native_time(sdk, root, len(html), runs)
    data = dict(platform=platform.platform(), sdk=str(sdk), runs=runs, warmups=2,
                native_ns=samples, native_us=median((p["large"]-p["small"])/2_000_000 for p in samples),
                html=len(html.encode()), seed=len((html.split("</template>")[0]+"</template>").encode()),
                csr_js=len(csr), ssr_js=len(js), measurements={})
    cases = ["csr", "eager", "visible", "repair"]
    with TEST["serve"]() as (server, url):
        for j in range(-2, runs):
            for case in (cases if j % 2 else reversed(cases)):
                page = "" if case == "csr" else html
                if case == "repair":
                    page = page.replace("</form>", "<b></b></form>")
                TEST["publish"](server, page, csr if case == "csr" else js)
                mime, body = server.files[TEST["PATH"]]
                if case == "eager":
                    body += b"<script>window.IntersectionObserver=undefined</script>"
                server.files[TEST["PATH"]] = (mime, body + BROWSER)
                with TEST["ROUTING"]["tab"](TEST["CHROME"], root / f"{case}-{j}", url, commands=True) as (ev, send):
                    send("Page.bringToFront")
                    try:
                        TEST["until"](lambda: ev('window.stats?.save!=null && performance.getEntriesByName("first-contentful-paint").length'), 4)
                    except AssertionError:
                        print(case, ev('[window.stats,document.visibilityState,document.body.innerText,performance.getEntriesByType("paint").length]'))
                        raise
                    assert ev("attached") == (case in ("csr", "eager"))
                    assert ev('document.querySelector("app-comments p").textContent') == "保存済み 東京"
                    assert ev('document.querySelector("p").textContent') == "検索語 大阪"
                    result = ev('({...stats,fcp:performance.getEntriesByName("first-contentful-paint")[0].startTime})')
                    ev('document.links[0].click()')
                    assert ev('location.pathname==="/" && !document.querySelector("form")')
                    send("HeapProfiler.collectGarbage")
                    result["homeHeap"] = send("Runtime.getHeapUsage")["result"]["usedSize"]
                    if j >= 0:
                        data["measurements"].setdefault(case, []).append(result)
                    data["browser"] = ev("navigator.userAgent")
            print("round", j+1, flush=True)
    data["medians"] = {k: {key: median(v[key] for v in group) for key in group[0]}
                       for k, group in data["measurements"].items()}
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("sdk", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("--runs", type=int, default=9)
    args = parser.parse_args()
    with TemporaryDirectory() as folder:
        report = compare(args.sdk.resolve(), Path(folder).resolve(), args.runs)
        args.report.write_text(json.dumps(report, indent=2))
        print(report["native_us"], report["medians"])
