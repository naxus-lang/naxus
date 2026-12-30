"""Check the component stylesheet at its own source location."""
import argparse
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory

WEB = runpy.run_path(str(Path(__file__).with_name("test-web-screens.py")))


def check(sdk, root):
    src = WEB["fixture"](root)
    owner = src / "shell.nx"
    sheet = src / "app.css"
    source = WEB["SHELL"].replace("templateUrl:", 'styleUrl: "./app.css", templateUrl:')
    owner.write_text(source)
    run = WEB["run"]

    def reject():
        reason = "missing or external Web CSS ./app.css"
        check = run(sdk, root, "check", error=reason)
        build = run(sdk, root, "build", error=reason)
        assert check == build, (check, build)
        assert f"{owner}\n1\n{source.index('styleUrl') + 1}\n" in check, check

    reject()
    sheet.write_text(".title { padding: 12px; }\n:host(.compact) .title { padding: 4px; }\n")
    run(sdk, root, "check")
    run(sdk, root, "build")
    sheet.unlink()
    reject()
    print("Web styleUrl initial failure, recovery and deletion matched check and build")


SHEET = """/* Keep :host(.comment) */
.title { padding: 12px; --quoted: ":host(.literal)"; }
:host(.compact) .title { padding: 4px; }
"""
LATE = ".title { padding: 7px; }\n"


def components(sdk, app, chrome):
    src = WEB["fixture"](app)
    write = WEB["write"]
    write(app / "index.html", '<!doctype html><head><style>.title { color: green }</style></head>'
          '<body><app-root></app-root><app-root class="compact"></app-root></body>')
    write(src / "main.nx", WEB["ROUTED"])
    write(src / "shell.nx", "import { Child } from './child.nx';\n" +
          WEB["SHELL"].replace("templateUrl:", 'styleUrl: "./shell.css", templateUrl:'))
    write(src / "shell.html", '<h1 class="title">Shell</h1><app-child></app-child>'
          '<a [routerLink]="/next">Next</a><router-outlet></router-outlet>')
    write(src / "shell.css", SHEET)
    write(src / "child.nx", '@Component({selector:"app-child",templateUrl:"./child.html"}) class Child {}')
    write(src / "child.html", '<p class="title">Child</p>')
    write(src / "next.nx", '@Component({styleUrl:"./next.css",templateUrl:"./next.html"}) class Next {}')
    write(src / "next.css", LATE)
    write(src / "next.html", '<p class="title">Next</p>')
    write(src / "app-routes.nx", "import { Next } from './next.nx';\n" +
          WEB["TABLE"].replace('"/next", component: Home', '"/next", component: Next, lazy: true'))

    def build(mode):
        WEB["run"](sdk, app, "build", *(["--release"] if mode == "release" else []))
        public = app / "out" / mode / ".naxus-web/public"
        main = (public / "main.mjs").read_text()
        assert main.count("padding: 12px") == 1 and ":scope:is(.compact)" in main
        assert ":host(.literal)" in main and ":host(.comment)" in main
        assert "padding: 7px" not in main
        chunks = {p.name: p.read_bytes() for p in public.glob("screen-*.mjs")}
        return main, chunks

    for mode in ("debug", "release"):
        main, chunks = build(mode)
        assert sum(b"padding: 7px" in s for s in chunks.values()) == 1
        write(src / "next.css", LATE.replace("7px", "9px"))
        edited, new = build(mode)
        assert edited != main and len(set(chunks) - set(new)) == 1
        assert sum(b"padding: 9px" in s for s in new.values()) == 1
        assert all(b"padding: 7px" not in s for s in new.values())
        write(src / "next.css", LATE)
        assert build(mode) == (main, chunks)
    print("Scoped root CSS and isolated lazy sheet changes and restoration passed", flush=True)
    if not chrome:
        return
    routing = runpy.run_path(str(Path(__file__).with_name("test-routing.py")))
    dev = routing["DEV"]
    with routing["serve"](sdk, app) as url:
        with dev["tab"](chrome, app.parent / "css-profile", url) as evaluate:
            dev["until"](lambda: evaluate("document.querySelectorAll('app-child p').length === 2"))
            count = "document.querySelectorAll('style[data-nx-sheet]').length"
            assert evaluate(count) == 1
            assert evaluate("Array.from(document.querySelectorAll('.title'),n=>getComputedStyle(n).paddingTop)") == [
                "12px", "0px", "4px", "0px"]
            assert evaluate("Array.from(document.querySelectorAll('.title'),n=>getComputedStyle(n).color)") == [
                "rgb(0, 128, 0)"] * 4
            # Observe the first insertion into each outlet, before the next paint.
            evaluate("""window.initial=[];
            for (const host of document.querySelectorAll('router-outlet')) {
              new MutationObserver(() => {
                const title=host.querySelector('.title');
                if (title) initial.push(getComputedStyle(title).paddingTop);
              }).observe(host,{childList:true,subtree:true});
            }
            document.querySelector('app-root a').click()""")
            dev["until"](lambda: evaluate("document.querySelectorAll('router-outlet .title').length === 2"))
            first = evaluate("initial")
            assert len(first) >= 2 and set(first) == {"7px"}, first
            assert evaluate(count) == 2
    print("Two roots, scoped CSS, common styles and lazy insertion passed")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Python assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path)
    parser.add_argument("--chrome", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        check(args.sdk.resolve(), root / "diagnostics")
        components(args.sdk.resolve(), root / "scope", args.chrome)
