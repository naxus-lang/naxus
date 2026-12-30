"""Exercise generated ES modules in real Chromium. No bundler or development server."""
import argparse
import json
import os
import shutil
import subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import perf_counter

import blocks_browser
import forms_browser
import component_browser
import store_browser
from js_browser import CASES, PROFILES, cli, sample

# Observe writes before module evaluation. A duplicate render could otherwise
# produce the right text while executing the same handler more than once.
OBSERVE = '''<script>
const errors = [];
window.addEventListener("error", e => errors.push(e.message || "load failure"), true);
window.addEventListener("unhandledrejection", e => errors.push(String(e.reason)));
const total = document.getElementById("total");
let initial = 0;
// The initial render completes before load. Later checks drain the queue
// synchronously after each dispatch, before the observer callback runs.
const writes = new MutationObserver(records => { initial += records.length; });
if (total) writes.observe(total, {childList: true});
</script>'''

SEARCH = '''
const input = document.getElementById("query");
const term = document.getElementById("term");
function check(query, expected, count) {
  if (input.value !== query || term.textContent !== query || term.childElementCount ||
      total.textContent !== String(expected) || count !== 1)
    throw new Error(JSON.stringify([input.value, term.textContent, total.textContent, count]));
}
check("", 70, initial);
for (const [query, expected] of cases) {
  input.value = query;
  input.dispatchEvent(new Event("input", {bubbles:true}));
  check(query, expected, writes.takeRecords().length);
  document.getElementById("clear").click();
  check("", 70, writes.takeRecords().length);
}
'''


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        item = self.server.files.get(self.path)
        if item is None:
            self.send_error(404)
            return
        mime, body = item
        self.send_response(200)
        self.send_header('Content-Type', mime + '; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def run(chrome, server, work, profile, test, expected_error='', action=SEARCH, before='', after='', observe=''):
    url = f'/out/{profile}/main.mjs'
    page = (work / 'index.html').read_text().replace('/debug/', f'/{profile}/')
    assert page.count('<script') == 1 and f'<script type="module" src=".{url}"></script>' in page
    if test == 'missing':
        page = page.replace('id="total"', 'id="absent"')
    if test == 'wrong-type':
        page = page.replace('<input id="query" autocomplete="off">', '<span id="query"></span>')
    check = f'''<script>
window.addEventListener("load", () => {{
  const cases = {json.dumps(CASES)};
  setTimeout(() => {{
    try {{
      {action}
    }} catch (e) {{ errors.push(String(e)); }}
    setTimeout(() => {{
      const expected = {json.dumps(expected_error)};
      const ok = expected ? errors.length === 1 && errors[0].includes(expected) : !errors.length;
      document.body.dataset.result = ok ? "passed" : JSON.stringify(errors);
    }}, 0);
  }}, 0);
}});
</script>'''
    # Capture initial mutation records before the first task. The application
    # itself is unmodified except for explicit lifecycle instrumentation.
    page = page.replace('<script type="module"', OBSERVE + observe + '<script type="module"') + check
    server.files = {'/': ('text/html', page.encode()), url: ('text/javascript', before.encode() + (work / url[1:]).read_bytes() + after.encode())}
    with TemporaryDirectory(prefix='naxus-chrome-') as folder:
        started = perf_counter()
        result = subprocess.run([chrome, '--headless', '--disable-background-networking', '--disable-sync',
                                 '--no-first-run', '--disable-extensions', '--no-default-browser-check',
                                 '--user-data-dir=' + folder, '--virtual-time-budget=1000', '--dump-dom',
                                 f'http://127.0.0.1:{server.server_port}/'],
                                capture_output=True, timeout=35, text=True)
        assert result.returncode == 0 and '<body data-result="passed">' in result.stdout, (
            test, result.stdout[result.stdout.find('<body'):][:950], result.stderr[-500:])
        if 'DOM metrics ' in result.stdout:
            print(profile, result.stdout.split('<!--DOM metrics ')[1].split('-->')[0])
        print(profile, test, 'passed', len(server.files[url][1]), 'B',
              round(1000 * (perf_counter() - started), 1), 'ms including Chrome process')


def verify(sdk, chrome, work, server):
    sample(work)
    for profile, flags in PROFILES:
        cli(sdk, work, 'build', *flags)
        run(chrome, server, work, profile, 'search')
    run(chrome, server, work, 'debug', 'missing', 'Missing element #total', '')
    run(chrome, server, work, 'debug', 'wrong-type', 'Expected input #query', '')
    (work / 'labels.nx').write_text('namespace Labels { const City = "京都"; }')
    (work / 'main.nx').write_text('''import { Browser } from "@naxus/browser/browser";
    import { Labels } from "./labels.nx";
    class App {
      constructor(private browser: Browser) {}
      run() {
        let city = Labels.City;
        this.browser.setText("total", city);
        return 0.0;
      }
    }''')
    for profile, flags in PROFILES:
        cli(sdk, work, 'build', *flags)
        run(chrome, server, work, profile, 'namespace string', action=
            'if (total.textContent !== "京都") throw Error(total.textContent);')
    # Two registrations of the same method use the same JS function identity.
    # The method is reachable only through the event and retains its DI state.
    (work / 'counter.nx').write_text('''class Counter {
      private count: int;
      next(): int { this.count = this.count + 1; return this.count; }
    }''')
    (work / 'main.nx').write_text('''import { Browser } from "@naxus/browser/browser";
    import { Counter } from "./counter.nx";
    import { SessionStorage } from "@naxus/browser/session-storage";
    class App {
      constructor(private browser: Browser, private counter: Counter, private storage: SessionStorage) {}
      increment(): void { this.browser.setI64("total", i64(9007199254740992) + i64(this.counter.next())); }
      run() {
        this.storage.write("counter", "active", 2592000000);
        this.browser.onClick("clear", this.increment);
        this.browser.onClick("clear", this.increment);
        return 0.0;
      }
    }''')
    cli(sdk, work, 'build')
    run(chrome, server, work, 'debug', 'shared state', action='''
if (total.textContent !== "") throw new Error("premature callback");
const saved = JSON.parse(sessionStorage.getItem("counter"));
if (saved.value !== "active" || saved.until - Date.now() <= 2147483647) throw new Error("session lifetime");
for (let i = 1n; i <= 5n; i++) {
  document.getElementById("clear").click();
  if (total.textContent !== String(9007199254740992n + i)) throw new Error(total.textContent);
}''')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sdk', type=Path)
    parser.add_argument('--chrome', default=os.environ.get('CHROME') or shutil.which('chromium')
                        or shutil.which('google-chrome') or '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
    args = parser.parse_args()
    if not shutil.which(args.chrome):
        parser.error('Chrome or Chromium is required. Specify --chrome or CHROME.')
    with TemporaryDirectory() as tmp, HTTPServer(('127.0.0.1', 0), Fixture) as server:
        server.files = {}
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            verify(args.sdk.resolve(), args.chrome, Path(tmp).resolve() / 'app', server)
            component_browser.verify(args.sdk.resolve(), args.chrome, Path(tmp).resolve() / 'components', server, run)
            store_browser.verify(args.sdk.resolve(), args.chrome, Path(tmp).resolve() / "store", server, run)
            store_browser.models(args.sdk.resolve(), args.chrome, Path(tmp).resolve() / "store-model", server, run)
            store_browser.nullable(args.sdk.resolve(), args.chrome, Path(tmp).resolve() / "store-nullable", server, run)
            blocks_browser.verify(args.sdk.resolve(), args.chrome, Path(tmp).resolve() / "blocks", server, run)
            forms_browser.verify(args.sdk.resolve(), args.chrome, Path(tmp).resolve() / "forms", server, run)
        finally:
            server.shutdown()
            worker.join()
