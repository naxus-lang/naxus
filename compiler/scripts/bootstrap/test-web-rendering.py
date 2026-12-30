"""Verify rendering policy inheritance using the checked SDK table."""
import argparse
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory

WEB = runpy.run_path(str(Path(__file__).with_name("test-web-screens.py")))
IMPORTS = """import { Routes } from '@naxus/router/routes';
import { RenderMode } from '@naxus/router/render-mode';
import { Home } from './home.nx';
"""
PARENT = """@Routes({ pages: [
  { path: "/", component: Home, render: RenderMode.Static },
  { path: "/articles", render: RenderMode.Server, revalidate: 60, children: CHILDREN }
] })
class AppRoutes {}
"""
CHILDREN = """[
  { path: "", component: Home },
  { path: "latest", component: Home, render: RenderMode.Server },
  { path: "ranking", component: Home, revalidate: 300, render: RenderMode.Server },
  { path: "profile", component: Home, render: RenderMode.Client },
  { path: ":slug", params: SlugParams, component: Home }
]"""


def exercise(sdk, root):
    run, write = WEB["run"], WEB["write"]
    src = WEB["fixture"](root)
    write(src / "main.nx", WEB["ROUTED"])
    write(src / "shell.html", "<router-outlet></router-outlet>")
    write(src / "slug-params.nx", "struct SlugParams { slug: string; }")
    params = "import { SlugParams } from './slug-params.nx';\n"
    child = src / "article-routes.nx"
    table = src / "app-routes.nx"
    separate = (IMPORTS + "import { ArticleRoutes } from './article-routes.nx';\n"
                + PARENT.replace("CHILDREN", "ArticleRoutes"))
    inline = IMPORTS + params + PARENT.replace("CHILDREN", CHILDREN)
    write(child, IMPORTS + params + "@Routes({ pages: " + CHILDREN + " }) class ArticleRoutes {}")

    def check(text, interval, release=False):
        write(table, text)
        run(sdk, root, "check")
        run(sdk, root, "build", *(["--release"] if release else []))
        mode = "release" if release else "debug"
        record = root / "out" / mode / ".naxus-web/web-v1"
        rows = record.read_text().splitlines()
        pages = [line.split() for line in rows if line.startswith("page ")]
        times = {int(k): int(v) for _, k, v in
                 (line.split() for line in rows if line.startswith("revalidate "))}
        result = [(path, render, times.get(i)) for i, (_, parent, component, render, path)
                  in enumerate(pages, 1) if component != "-"]
        assert result == [("/", "static", None), ("/articles", "server", interval),
                          ("/articles/latest", "server", None), ("/articles/ranking", "server", 300),
                          ("/articles/profile", "client", None), ("/articles/:slug", "server", interval)], result
        # The grouping entry also records the inherited policy.
        assert times == {2: interval, 3: interval, 5: 300, 7: interval}, times
        return result

    first = check(separate, 60)
    second = check(separate.replace("60", "120"), 120)
    assert [a[0] for a, b in zip(first, second) if a != b] == ["/articles", "/articles/:slug"]
    assert check(inline, 60, release=True) == first
    for option, expected in [
        ("revalidate: 300", "revalidate requires"),
        ("render: RenderMode.Client, revalidate: 3", "revalidate requires"),
        ("revalidate: 1, render: RenderMode.Static", "revalidate requires"),
        *((f"render: RenderMode.Server, revalidate: {value}", "positive integer seconds")
          for value in ("0", "-1", "1.5", '"20"')),
    ]:
        write(table, inline.replace("revalidate: 300, render: RenderMode.Server", option))
        diagnostic = run(sdk, root, "check", error=expected)
        assert str(table) in diagnostic and run(sdk, root, "build", error=expected) == diagnostic, diagnostic
    assert check(separate, 60) == first
    print("Rendering policy, inherited intervals, explicit replacements and invalid overrides passed")


def choices(sdk, app, chrome):
    run, write = WEB["run"], WEB["write"]
    src = WEB["fixture"](app)
    table = src / "app-routes.nx"
    write(src / "main.nx", WEB["ROUTED"])
    write(src / "shell.html", WEB["OUTLET"])
    write(src / "other.nx", '@Component({ templateUrl: "./other.html" }) class Other {}')
    write(src / "other.html", "<p>Other</p>")
    guard = """import { RouteSnapshot } from '@naxus/router/route-snapshot';
class First {
  canMatch(route: RouteSnapshot): boolean {
    if (route.path == "/both") { return true; }
    return false;
  }
}
"""
    write(src / "first.nx", guard)
    write(src / "second.nx", guard.replace("First", "Second").replace(
        '== "/both") { return true; }\n    return false;', '== "/none") { return false; }\n    return true;'))
    write(src / "number-params.nx", "struct NumberParams { id: int; }")
    write(src / "text-params.nx", "struct TextParams { id: string; }")
    header = """import { Routes } from '@naxus/router/routes';
import { Home } from './home.nx';
import { Other } from './other.nx';
import { First } from './first.nx';
import { Second } from './second.nx';
"""
    pairs = [f'  {{ path: "/{path}", component: {screen}, canMatch: [{name}] }}'
             for path in ("both", "second", "none")
             for screen, name in (("Home", "First"), ("Other", "Second"))]
    valid = header + "@Routes({ pages: [\n" + ",\n".join(pairs) + "\n] }) class AppRoutes {}"
    types = ("import { NumberParams } from './number-params.nx';\n"
             "import { TextParams } from './text-params.nx';\n")
    wrong = types + valid.replace("/both", "/:id").replace(
        '"/:id", component: Home', '"/:id", params: NumberParams, component: Home').replace(
        '"/:id", component: Other', '"/:id", params: TextParams, component: Other')
    for bad in [valid.replace(", canMatch: [First]", "", 1), wrong]:
        write(table, bad)
        message = run(sdk, app, "check", error="ambiguous route")
        assert str(table) in message and "previous route" in message, message
        assert run(sdk, app, "build", error="ambiguous route") == message
    write(table, valid)
    run(sdk, app, "check")
    run(sdk, app, "build")
    print("Same path, conflicting parameter types and unreachable candidates checked", flush=True)
    if not chrome:
        return
    routing = runpy.run_path(str(Path(__file__).with_name("test-routing.py")))
    dev = routing["DEV"]
    with routing["serve"](sdk, app) as url:
        for path, expected in [("both", "Child"), ("second", "Other"), ("none", ""), ("missing", "")]:
            with dev["tab"](chrome, app.parent / path, url + "/" + path) as evaluate:
                dev["until"](lambda: evaluate("Array.from(document.querySelectorAll('router-outlet'),"
                                              "n=>n.textContent.trim())") == [expected] * 2)
    print("First allowed screen, fallback and ordinary unmatched path on two roots passed")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Python assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path)
    parser.add_argument("--chrome", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        exercise(args.sdk.resolve(), root / "rendering")
        choices(args.sdk.resolve(), root / "choices", args.chrome)
