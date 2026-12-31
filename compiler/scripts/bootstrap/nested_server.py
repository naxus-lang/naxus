"""Use independent Native listeners for the public API and the nested Web app."""
from contextlib import contextmanager
from http.client import HTTPConnection
import json
from pathlib import Path
import re
import runpy
import shutil
import socket
import subprocess
import time
from urllib.parse import urlsplit

import fixtures_support
from js_browser import cli, PROFILES

FIXTURES = Path(__file__).resolve().parent / "fixtures"
NESTED = FIXTURES / "nested-server"
listening = runpy.run_path(str(FIXTURES.parent / "test-static-web.py"))["listening"]
LOCAL = "127.0.0.1"


@contextmanager
def listener(sdk, app, profile, flags, log):
    with socket.socket() as reservation:
        reservation.bind((LOCAL, 0))
        port = reservation.getsockname()[1]
        entry = app / "main.nx"
        entry.write_text(entry.read_text().replace("listen(19084)", f"listen({port})"))
        cli(sdk, app, "build", *flags)
    with log.open("wb") as output, subprocess.Popen(
            [app / "out" / profile / "instance-server"], cwd=app, stdout=output) as proc:
        try:
            for _ in range(250):
                assert proc.poll() is None, (app, proc.returncode, log.read_text())
                with socket.socket() as sock:
                    if sock.connect_ex((LOCAL, port)) == 0:
                        break
                time.sleep(.02)
            else:
                raise TimeoutError(app)
            yield port
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def payload(work, raw):
    (work / "api/settings.json").write_text(raw)


def reads(work):
    return (work / "api.log").read_bytes().count(b"GET|")


@contextmanager
def server(sdk, work, profile, flags, source, output):
    api = work / "api"
    shutil.copytree(FIXTURES / "instance-server", api)
    shutil.copyfile(NESTED / "api-controller.nx", api / "api-controller.nx")
    shutil.copyfile(NESTED / "feed.nx", api / "feed.nx")
    main = api / "main.nx"
    main.write_text(main.read_text().replace("InstanceController", "ApiController").replace(
        "instance-controller", "api-controller"))
    payload(work, '{"title":"公開情報"}')
    with listener(sdk, api, profile, flags, work / "api.log") as upstream:
        app = work / "server"
        shutil.copytree(FIXTURES / "instance-server", app)
        for name in ("settings-controller.nx", "settings-data.nx", "settings-title.nx"):
            shutil.copyfile(NESTED / name, app / name)
        controller = app / "instance-controller.nx"
        controller.write_text(controller.read_text().replace('"/test"', '"/api/test"'))
        (app / "server-views.nx").write_text(source)
        (app / "main.nx").write_text((NESTED / "web-app.nx").read_text().replace(
            "configure(19085)", f"configure({upstream})"))
        with listener(sdk, app, profile, flags, work / "web.log") as port:
            with listening(output / ".naxus-web/native", work, api=port) as web:
                yield f"http://{LOCAL}:{web}/api/settings/security"


def get_page(target):
    client = HTTPConnection(LOCAL, target.port, timeout=5)
    try:
        client.request("GET", target.path)
        response = client.getresponse()
        return response.status, response.read().decode()
    finally:
        client.close()


def check_responses(work, url):
    previous = reads(work)
    target = urlsplit(url)
    for count, (body, expected) in enumerate([
            ('{"title":"前の要求"}', 200),
            ('{"title":42}', 400),
            ('{"title":""}', 400)], 1):
        payload(work, body)
        status, html = get_page(target)
        assert status == expected, (status, html)
        if status == 200:
            assert html.count("<!--nx-->前の要求<!--/nx-->") == 2, html
        else:
            assert "前の要求" not in html and "<h1>" not in html, html
        assert reads(work) == previous + count, (previous, count, reads(work))
    payload(work, '{"title":"公開情報"}')


def check_dynamic_responses(work, url, version):
    target = urlsplit(url)
    for count, (title, shown, hidden) in enumerate([
            ("公開情報", "既定値", "変更値"), ("応答<&", "変更値", "既定値")], 1):
        payload(work, json.dumps({"title": title}, ensure_ascii=False))
        status, html = get_page(target)
        assert status == 200 and reads(work) == count, (status, html, reads(work))
        assert html.count('data-nx-route="2"') == html.count("data-nx-dynamic") == 2, html
        assert html.count(f'data-nx-version="{version}"') == 2, html
        assert html.count(shown) == 2 and hidden not in html, html
        expected = "公開情報" if count == 1 else "応答&lt;&amp;"
        assert "応答<&" not in html and "&amp;lt;" not in html, html
        for host, parent, child in (("app", "親左", "左"), ("other", "親右", "右")):
            tree = html.split("<app-root id=" + host + ">")[1].split("</app-root>")[0]
            assert tree.count("<router-outlet") == 2 and tree.count("<app-menu") == 1, tree
            layout, leaf = tree.rsplit("<router-outlet", 1)
            assert f"<!--nx-->{parent}<!--/nx-->" in layout, layout
            assert f"<!--nx-->{child}<!--/nx-->" in leaf and shown in leaf, leaf
            assert f"<!--nx-->{expected}<!--/nx-->" in leaf, leaf


def prepare_registered_routing(app, overlay=None):
    # The compatibility survey still needs its original manual entry.
    # Keep that fixture intact and register the two hosts for the current SDK.
    fixtures_support.prepare_nested_routing(app)
    if overlay:
        shutil.copytree(overlay, app, dirs_exist_ok=True)
    # WebServer serves the real split modules. Route the test page and its
    # requests through its loopback /api/ mount on the same origin.
    for name in ("menu.html", "shell.html", "settings-layout.nx", "security.nx",
                 "search.nx", "security.html", "settings-guard.nx", "app-routes.nx"):
        path = app / name
        if path.is_file():
            path.write_text(path.read_text().replace('"/settings', '"/api/settings').replace(
                '"/test/search"', '"/api/test/search"').replace('path: "settings"', 'path: "api/settings"'))
    shutil.copyfile(NESTED / "registered-app.nx", app / "main.nx")
    (app / "naxus.toml").write_text('name = "nested-routing"\nversion = "1"\n')
    (app / "index.html").write_text('<!doctype html><body><app-root></app-root><app-root></app-root></body>')


def prepare_dynamic(app):
    prepare_registered_routing(app)
    template = app / "security.html"
    template.write_text(template.read_text() +
                        '@if (title == "公開情報") { <aside>既定値</aside> } @else { <aside>変更値</aside> }\n')


def dynamic_parent_child(sdk, work):
    # Check both branches in the initial response, before browser startup.
    app = work / "dynamic"
    prepare_dynamic(app)
    source = cli(sdk, app, "check", "--ssr-source")
    version = re.search(r'data-nx-version="([a-f0-9]{64})"', source)[1]
    for profile, flags in PROFILES:
        root = work / ("dynamic-" + profile)
        root.mkdir()
        cli(sdk, app, "build", *flags)
        output = app / "out" / profile
        assert version in (output / "main.mjs").read_text()
        with server(sdk, root, profile, flags, source, output) as url:
            check_dynamic_responses(root, url, version)
        print(profile, "dynamic child, both initial branches rendered once per host with one public GET", flush=True)
