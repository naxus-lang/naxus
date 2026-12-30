"""Compare checked UI operations through the real CLI, editor, and stdio LSP."""
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools/lsp/scripts"))
from lsp_client import position, session

EXAMPLES = ROOT / "compiler/examples"
IGNORE = shutil.ignore_patterns(".naxus", "out", ".DS_Store")


def prepare(work, name):
    root = work / name
    city = name in ("desktop", "web")
    shutil.copytree(EXAMPLES / ("store" if city else "browser-routing"), root, ignore=IGNORE)
    if name == "desktop":
        shutil.copyfile(root / "desktop-main.nx", root / "main.nx")
        manifest = root / "naxus.toml"
        manifest.write_text(manifest.read_text().replace('target = "js"\n', ""))
    if city:
        return root, root / "features/search/search.html"
    if name == "html":
        article = root / "features/article"
        shutil.copytree(Path(__file__).parent / "fixtures/hydration/article", article, dirs_exist_ok=True)
        route = article / "article-route.nx"
        route.write_text("import { RenderMode } from '@naxus/router/render-mode';\n" +
                         route.read_text().replace("params: ArticleParams",
                                                   "params: ArticleParams, render: RenderMode.Server"))
        return root, article / "article.html"
    return root, root / "app/app.html"


def invoke(sdk, root, *args, editor=False, bad=False):
    binary = sdk / "bin" / ("naxus-editor" if editor else "naxus")
    result = subprocess.run([binary, *map(str, args)], cwd=root, capture_output=True, text=True, timeout=40)
    assert result.returncode == int(bad), (args, result)
    lines = result.stdout.splitlines()
    while lines and lines[0] == "source":
        del lines[:2]
    return lines


def cases(name, good):
    if name == "route":
        tag = "<router-outlet></router-outlet>"
        yield good + "𠮷" + tag, "router-outlet", "duplicate router-outlet"
        yield good.replace(tag, "@if (true) {" + tag + "}"), "router-outlet", "expected fixed router-outlet"
    elif name == "html":
        yield good + "<app-comments></app-comments>", "app-comments", ""
        yield good.replace("<input ", '<input type="password" '), "type", "unsupported fixed type"
        yield good + "@if (true) {<p>京</p>}", "if", ""
        yield good + "<pre>京</pre>", "pre", "unsupported element pre"
    else:
        child = good.splitlines()[1]
        nested = good.replace(child, "<label>" + child + "</label>")
        if name == "web":
            yield good + child, "", ""
            yield nested, "", ""
            yield good.replace('[value]="query"', '[value]="123"'), "123", "expected string, got int"
        else:
            yield good + "<router-outlet></router-outlet>", "router-outlet", "unsupported desktop binding: element router-outlet"
            yield good + child, "", ""
            yield nested, "", ""
            yield good + child.replace('[value]="query"', '[value]="123"'), "123", "expected string, got int"
            yield good.replace('[value]="query"', '[value]="\'extra\'"'), "value", "input (expected a field, fixed string or row column)"
            yield good.replace("data-query", "data-other"), "data-other", "unsupported desktop binding: attribute"


def verify(sdk, work, name):
    root, page = prepare(work, name)
    good = page.read_text()
    overlay = work / "overlay"
    target = "store-search" if name == "desktop" else "main.mjs"
    with session(sdk / "bin/naxus-lsp", root) as client:
        version = 1
        initial = client.update(page, version, opening=True)
        assert initial == [], (name, initial)
        assert invoke(sdk, root, "check") == []
        assert invoke(sdk, root, "editor", page, "diagnostics", 0, editor=True) == []
        assert not (root / "out").exists()
        builds = [(root / "out" / mode / target, flags) for mode, flags in
                  (("debug", []), ("release", ["--release"]))]
        for path, flags in builds:
            invoke(sdk, root, "build", *flags)
            assert path.stat().st_size > 0
        for text, token, reason in cases(name, good):
            saved = [path.read_bytes() for path, _ in builds]
            bad = bool(reason)
            page.write_text(text)
            lines = invoke(sdk, root, "check", bad=bad)
            if bad:
                start = text.rindex("<" + token) + 1 if token.startswith(("app-", "router-")) else text.index(token)
                prefix = text[:start]
                assert lines[:3] == [str(page), str(1 + prefix.count("\n")),
                                     str(1 + len(prefix.split("\n")[-1]))], lines
                assert reason in lines[3] and lines[4:] == ["span", str(len(token))], lines
                span = dict(start=position(prefix), end=position(prefix + token))
            for path, flags in builds:
                result = invoke(sdk, root, "build", *flags, bad=bad)
                if bad:
                    assert result == lines, result
            if bad:
                assert [path.read_bytes() for path, _ in builds] == saved
            for dirty in (True, False):
                page.write_text(good if dirty else text)
                overlay.write_text(text)
                args = [page, overlay] if dirty else []
                assert invoke(sdk, root, "editor", page, "diagnostics", 0, *args, editor=True, bad=bad) == lines
                version += 1
                errors = client.update(page, version, text)
                if bad:
                    assert len(errors) == 1 and errors[0]["message"] == lines[3], errors
                    assert errors[0]["range"] == span, errors
                else:
                    assert not errors, errors
            version += 1
            assert client.update(page, version, good) == []
            page.write_text(good)
            print(name, lines[1:] if bad else "accepted", flush=True)
        if name == "route":
            page.write_text(good.replace("<router-outlet></router-outlet>", ""))
            missing = invoke(sdk, root, "check", bad=True)
            assert "missing router-outlet" in missing[-1], missing
            assert invoke(sdk, root, "editor", page, "diagnostics", 0, editor=True, bad=True) == missing
            assert invoke(sdk, root, "build", bad=True) == missing
            origin = root / "app/app-component.nx"
            assert missing[:3] == [str(origin), "8", "3"]
            version += 1
            assert client.update(page, version, page.read_text()) == []
            while not client.diagnostics.get(origin.as_uri()):
                client.read()
            issue, = client.diagnostics[origin.as_uri()]
            assert issue["message"] == missing[3] and issue["range"]["start"] == dict(line=7, character=2)
            page.write_text(good)
            version += 1
            assert client.update(page, version, good) == []
            while client.diagnostics.get(origin.as_uri()):
                client.read()
            print("missing outlet", missing[1:])
            profile = root / "features/profile/profile.html"
            nested = profile.read_text() + "<router-outlet></router-outlet>"
            profile.write_text(nested)
            lines = invoke(sdk, root, "check", bad=True)
            assert lines == [str(profile), "4", "2", "router-outlet requires routes on root", "span", "13"], lines
            assert invoke(sdk, root, "build", bad=True) == lines
            assert invoke(sdk, root, "editor", profile, "diagnostics", 0, editor=True, bad=True) == lines
            issue, = client.update(profile, 1, opening=True)
            assert issue["message"] == lines[3] and issue["range"] == dict(
                start=dict(line=3, character=1), end=dict(line=3, character=14))
            print("nested outlet", lines[1:])
        if name == "html":
            source = invoke(sdk, root, "check", "--ssr-source")
            assert any("renderArticleRoute(" in line for line in source)
            # A CSR-only screen must not inherit restrictions from SSR.
            home = root / "features/home/home.html"
            home.write_text(home.read_text() + "@if (true) {<p>京</p>}")
            assert invoke(sdk, root, "check", "--ssr-source") == source
            invoke(sdk, root, "build")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Python assertions required")
    signal.alarm(180)
    with TemporaryDirectory() as tmp:
        os.environ.pop("NAXUS_SDK", None)
        sdk = Path(sys.argv[1]).resolve()
        work = Path(tmp).resolve()
        verify(sdk, work, "desktop")
        # Only the old BrowserApplication examples need the private JS entry.
        comparison = work / "comparison"
        subprocess.run([sys.executable, "-B", Path(__file__).with_name("build-comparison.py"),
                        sdk, comparison], check=True)
        for name in ("web", "html", "route"):
            verify(comparison, work, name)
