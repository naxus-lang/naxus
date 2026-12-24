"""Extra workloads for measure-components.py --state. No instrumentation in SDK outputs."""
from pathlib import Path
import runpy
import shutil
from statistics import median
import subprocess
from time import perf_counter_ns

EDITS = """
console.log = () => {};
window.editBatch = async (kind,n) => {
  window.result = null;
  const input = document.querySelector("input");
  const edit = v => {
    input.value = v;
    input.dispatchEvent(new Event("input"));
  };
  const start = performance.now();
  for (let i = 0; i < n; i++) {
    if (kind === "burst") { edit("京"); edit("東京"); edit("大阪"); }
    else if (kind === "same") edit("大阪");
    else edit(i % 2 ? "大阪" : "東京");
    await 0;
  }
  const elapsed = performance.now() - start;
  if (input.value !== "大阪") throw Error("wrong final edit");
  if (kind !== "patch" && document.querySelector("li").textContent !== "大阪") throw Error("wrong city");
  window.result = elapsed * 1000/n;
};
"""


def fixtures(args, root, files, report, routing):
    report['sizes'] = {}
    for label, sdk in [('old', args.baseline), ('off', args.candidate)]:
        for kind in ['forms', 'store']:
            app = shutil.copytree(routing['EXAMPLES'] / kind, root / (label + kind), ignore=routing['IGNORE'])
            subprocess.run([sdk / 'bin/naxus', 'build', '--release'], cwd=app, check=True, stdout=subprocess.PIPE)
            body = (app / 'out/release/main.mjs').read_bytes()
            report['sizes'][label + kind] = len(body)
            path = '/?' + label + kind
            html = (app / 'index.html').read_text().replace('./out/debug/main.mjs', path + '.mjs')
            files[path] = ('text/html', html.encode())
            files[path + '.mjs'] = ('text/javascript', body + EDITS.encode())


def compare(args, root, report, stack, tabs, base, browser, series):
    for case, workloads in [('store', ('same', 'cities', 'burst')), ('forms', ('patch', ))]:
        for tab in tabs.values():
            tab[0](case)
        for kind in workloads:
            probes = {kind + '-' + k: (lambda t=t: t[7](kind, 100)) for k, t in tabs.items()}
            series(args, probes, report)
    # A test-only, unbatched observer. Both tabs use exactly the same main.mjs.
    direct = browser(stack, root, args, base, 'immediate', report)
    for t in (direct, tabs['trace']):
        t[0]('loop')
    series(args, {'send-immediate': lambda: direct[7]('search', 100),
                  'send-trace': lambda: tabs['trace'][7]('search', 100)}, report, min(args.runs, 36))
    assert report['medians']['send-immediate']['packets'] > report['medians']['send-trace']['packets'] > 0


def transport(args, root, report, debug, series):
    test = runpy.run_path(str(Path(__file__).with_name('test-state-debug.py')))
    app = test['fixture'](root / 'transport', 'store')
    with debug['session'](args.candidate, app, trace=True, driver=test['DRIVER']) as (c, page, _):
        debug['dom'](page, '3/0111')
        rss = []
        for i in range(48):
            debug['dom'](page, '1/0000' if i else '1/0111', 'many')
            test['until'](lambda: test['read'](c, 'actionHistory', limit=1)['latest'] == (i + 1) * 110)
            rss.append(int(subprocess.check_output(['ps', '-o', 'rss=', '-p', str(c.proc.pid)])))
        report['rss_kib_per_110_actions'] = rss

        def query(cmd):
            start = perf_counter_ns()
            data = c.call(cmd)
            elapsed = perf_counter_ns() - start
            assert data['complete']
            return {'us': elapsed / 1000}

        series(args, {cmd: lambda cmd=cmd: query(cmd) for cmd in ('stores', 'actionHistory', 'traceHistory')},
               report, min(args.runs, 60))


def deltas(report):
    # A difference of medians and the median paired difference need not coincide.
    report['paired'] = {}
    for key, samples in report['raw'].items():
        if not key.endswith('-off'):
            continue
        prior = report['raw'][key[: - 3] + 'old']
        for metric in report['medians'][key]:
            values = [b[metric] - a[metric] for a, b in zip(prior, samples)]
            report['paired'][key + '-' + metric] = {'raw':values, 'median':median(values)}
