"""Replay component lifetimes against the compiled Naxus client and HTTP server."""
from base64 import b64encode
from contextlib import closing, contextmanager, ExitStack
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import runpy
from select import select
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory

from js_browser import cli, PROFILES

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / "fixtures/component-instances"
DEV = runpy.run_path(str(HERE / "test-dev.py"))
CHROME = os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
until = DEV["until"]
STEPS = json.loads((FIXTURE / "steps.json").read_text())
LABELS = dict(close="閉じる", open="開く", first="応答1", second="応答2", notify="通知",
              submit="検索", request="通信", reverse="逆順", drop="末尾を削除",
              clear="全件削除", restore="東京を追加", compare="比較", rename="名称を更新")

# Read the UI at each step, including the order of the two identical hosts.
READ = """
[...document.querySelectorAll('app-search')].map(p => [
  p.querySelector('h1').textContent, [p.querySelector('input').value,
    Number(p.querySelector('p').textContent),
    ...[...p.querySelectorAll('app-row')].map(r =>
      [r.querySelector('input').value, Number(r.querySelector('p').textContent)])]
])
"""


def request_lifetimes(port):
    # Chrome pauses completed responses. Here the handlers are still suspended.
    def cancel(sock):
        sock.shutdown(socket.SHUT_WR)
        assert sock.recv(1) == b"", "response delivered after disconnect"

    with ExitStack() as stack:
        def connect():
            return stack.enter_context(closing(HTTPConnection("127.0.0.1", port, timeout=4)))

        held = {}
        for _ in range(17):  # HttpConfig admits 16 requests on two workers.
            conn = connect()
            conn.request("POST", "/test/search?hold", "東".encode())
            held[conn.sock] = conn
        # Any connection can lose the race. The 503 proves all slots are busy.
        ready, _, _ = select(list(held), [], [], 4)
        assert len(ready) == 1, len(ready)
        overflow = held.pop(ready[0]).getresponse()
        assert overflow.status == 503, overflow.status
        overflow.read()

        first, *others = held
        cancel(first)
        # Reuse the freed slot while 15 other responses have staged cookies.
        # On the same connection only the marked request may return a cookie.
        retry = connect()
        retry.connect()
        original = retry.sock
        for suffix, query, status, body in [
            ("?mark", "京", 200, b"2"), ("", "東", 200, b"1"),
            ("", "?", 400, b"unknown query"), ("", "京", 200, b"2"),
        ]:
            retry.request("POST", "/test/search" + suffix, query.encode())
            response = retry.getresponse()
            actual = response.status, response.read()
            assert actual == (status, body), actual
            assert retry.sock is original
            cookies = response.headers.get_all("Set-Cookie", [])
            assert cookies == (["scope=current; Path=/; SameSite=Lax; HttpOnly"] if suffix else []), cookies
        for sock in others:
            cancel(sock)


@contextmanager
def server(sdk, root, profile, flags, *, registered=False):
    app = root / "server"
    shutil.copytree(HERE / "fixtures/instance-server", app)
    if registered:
        # Registered CSR mounts the component selector in the original
        # same-origin page. Retain the legacy host for comparison SDKs.
        page = app / "instance-controller.nx"
        html = page.read_text()
        assert html.count("<div id=app></div>") == 1
        page.write_text(html.replace("<div id=app></div>", "<app-board id=app></app-board>"))
    # The current SDK requires a literal port. Reserve it through compilation.
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
        entry = app / "main.nx"
        entry.write_text(entry.read_text().replace("listen(19084)", f"listen({port})"))
        cli(sdk, app, "build", *flags)
    proc = subprocess.Popen([app / "out" / profile / "instance-server"], cwd=app)
    try:
        def ready():
            assert proc.poll() is None, proc.returncode
            with socket.socket() as sock:
                return sock.connect_ex(("127.0.0.1", port)) == 0
        until(ready)
        for _ in range(2):  # Refill every slot to catch leaks after cancellation.
            request_lifetimes(port)
        print(profile, "request isolation, cancellation, keep-alive and slot reuse passed", flush=True)
        yield f"http://127.0.0.1:{port}/test/page"
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def click(op, host="document"):
    return f"[...{host}.querySelectorAll('button')].find(b => b.textContent === '{LABELS[op]}').click()"


def scenario(root, url, js, steps):
    events, errors, held, frames, modules = [], [], [], [], []
    cancelled = set()
    requests = {}

    def observe(msg):
        kind, data = msg["method"], msg.get("params", {})
        if kind == "Runtime.consoleAPICalled":
            events.extend(a.get("value") for a in data["args"])
        elif kind == "Runtime.exceptionThrown":
            errors.append(data["exceptionDetails"])
        elif kind == "Fetch.requestPaused":
            held.append(data)
        elif kind == "Network.loadingFailed" and data.get("canceled"):
            cancelled.add(data["requestId"])
        elif kind == "Debugger.paused":
            frames.append(data["callFrames"][0])
        elif kind == "Debugger.scriptParsed" and data.get("isModule"):
            modules.append(data["scriptId"])

    with DEV["tab"](CHROME, root, url, commands=True, on_event=observe) as (ev, send):
        def command(method, **params):
            reply = send(method, **params)
            assert "result" in reply, (method, reply)
            return reply["result"]

        def wait_for(test):
            # Drain CDP events even when execution is paused in the debugger.
            until(lambda: command("Runtime.getIsolateId") and test())

        command("Runtime.enable")
        command("Network.enable")
        command("Fetch.enable", patterns=[{"urlPattern": "*/test/search", "requestStage": "Response"}])
        if any(s["action"] == "recreateAtDelivery" for s in steps):
            command("Debugger.enable")
        until(lambda: ev('!!document.getElementById("app")'))
        # Load the exact generated module bytes into the Naxus page. All
        # requests still use its same-origin Naxus server, without a proxy.
        module = "data:text/javascript;base64," + b64encode(js).decode()
        reply = command("Runtime.evaluate", expression=f'import("{module}")', awaitPromise=True)
        assert "exceptionDetails" not in reply, reply
        expected = {}
        for step in steps:
            action = step["action"]
            side, _, op = action.rpartition(".")
            if side:
                ev(f"""window.panel = [...document.querySelectorAll('app-search')]
                    .find(p => p.querySelector('h1').textContent === '{side}'); 0""")
            if op in ("edit", "pick"):
                selector = "input" if op == "edit" else "app-row input"
                index = step.get("row", 0)
                ev(f"panel.querySelectorAll('{selector}')[{index}].focus()")
                ev("document.activeElement.select()")
                command("Input.insertText", text=step["value"])
            elif op == "select":
                name, start, end = step["selection"]
                ev(f"""window.rows = [...panel.querySelectorAll('app-row input')];
                    window.field = rows.find(r => r.value === '{name}');
                    window.focusLost = false;
                    field.addEventListener("blur", () => window.focusLost = true);
                    field.focus(); field.setSelectionRange({start},{end})""")
            elif op in ("release", "recreateAtDelivery"):
                request = requests.pop(step["reply"])
                if op == "recreateAtDelivery":
                    # Stop after response.text() but before the ticket/live checks.
                    line = js.splitlines().index(b'    deliver("response", reply.status, raw, type);')
                    script, = modules
                    pause = command("Debugger.setBreakpoint", location={"scriptId": script, "lineNumber": line})
                reply = send("Fetch.continueResponse", requestId=request["requestId"])
                if op == "recreateAtDelivery":
                    wait_for(lambda: frames)
                    frame, = frames
                    assert frame["functionName"] == "send"
                    def inspect(expression):
                        result = command("Debugger.evaluateOnCallFrame", callFrameId=frame["callFrameId"],
                                         expression=expression, includeCommandLineAPI=True, returnByValue=True)
                        assert "exceptionDetails" not in result, result
                        return result["result"]["value"]
                    assert inspect("[raw,owner.live,live()]") == ["1", True, True]
                    assert inspect("owner.off.includes(dispose)")
                    # Run the actual listeners and flush each scheduled render
                    # while the old completion is suspended. Never edit the owner.
                    for operation in ("close", "open"):
                        button = click(operation).removesuffix(".click()")
                        inspect(f"getEventListeners({button}).click[0].listener();nxFlush();true")
                    state = inspect("[owner.live,live()]")
                    assert state == [False, False], state
                    assert inspect("owner.off.length") == 0
                    print("held after body read; owner.live and ticket pending:", state)
                    command("Debugger.removeBreakpoint", breakpointId=pause["breakpointId"])
                    command("Debugger.resume")
                elif step["events"]:
                    assert "result" in reply, reply
                    wait_for(lambda: events)
                else:
                    # An aborted interception may already have disappeared.
                    wait_for(lambda: request["networkId"] in cancelled)
                    print("cancelled", step["reply"])
            elif op != "mount":
                ev(click(op, "panel" if side else "document"))
                if "hold" in step:
                    wait_for(lambda: held)
                    req = held.pop(0)
                    assert req["responseStatusCode"] == 200, req
                    assert req["request"]["url"] == url.removesuffix("page") + "search"
                    assert req["request"]["postData"] == expected[side][0]
                    requests[step["hold"]] = req
            for key in ("L", "R"):
                if key in step:
                    if step[key] is None:
                        del expected[key]
                    else:
                        expected[key] = step[key]
            actual = ev(READ)
            print(action, events, actual, flush=True)
            assert not errors, errors
            assert actual == [[k, expected[k]] for k in sorted(expected)], (action, actual, expected)
            assert ev("document.querySelector('#app > p')?.textContent ?? ''") == ("" if "L" in expected else "左は非表示")
            assert ev("[...document.querySelectorAll('app-search > p')].filter(p => p.textContent === '該当なし').length") == sum(len(p) == 2 for p in expected.values())
            assert events == step["events"], (action, events, step["events"])
            events.clear()
            if "selection" in step:
                assert ev("document.activeElement === field && !window.focusLost")
                assert ev("[field.value,field.selectionStart,field.selectionEnd]") == step["selection"]
            if op == "reverse":
                assert ev("[...panel.querySelectorAll('app-row input')].every((r,i) => r === rows[1-i])")
        assert not requests and not held and not errors


def inherited_scope(sdk, app):
    board = app / "board.nx"
    state = app / "pulse-state.nx"
    source = board.read_text()
    original = state.read_text()
    # Only the base of Responses now requests BoardScope.
    state.write_text(original.replace("@Scoped(BoardScope)", ""))
    board.write_text(source.replace("scope: BoardScope,", ""))
    reason = "missing DI scope BoardScope for Responses"
    diagnostic = cli(sdk, app, "check", fail=True)
    assert reason in diagnostic and str(board) in diagnostic, diagnostic
    assert cli(sdk, app, "build", fail=True) == diagnostic
    for binary in ("naxus", "naxus-editor"):
        result = subprocess.run([sdk / "bin" / binary, "editor", app / "main.nx", "diagnostics",
                                 "0", board, board], cwd=app, capture_output=True, text=True, timeout=15)
        assert result.returncode == 1 and reason in result.stdout, result
    state.write_text(original)
    board.write_text(source)
    cli(sdk, app, "check")


def main(sdk):
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        app = root / "app"
        shutil.copytree(FIXTURE, app, ignore=shutil.ignore_patterns("out", ".naxus"))
        inherited_scope(sdk, app)
        for profile, flags in PROFILES:
            cli(sdk, app, "build", *flags)
            js = (app / "out" / profile / "main.mjs").read_bytes()
            with server(sdk, root / profile, profile, flags) as url:
                for case, parts in STEPS["cases"].items():
                    steps = [step for part in parts for step in STEPS[part]]
                    scenario(root / profile / case, url, js, steps)
                    print(profile, case, len(steps), "steps passed", flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
