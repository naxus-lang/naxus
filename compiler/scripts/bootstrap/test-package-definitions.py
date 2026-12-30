"""Check same-name package declarations via actual SDK stdio LSP requests."""
import json
from pathlib import Path
import signal
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlparse


def exercise(server, root, workspace=False, queries=None):
    diagnostics = {}
    serial = 0

    def send(method, params, request=False):
        nonlocal serial
        msg = dict(jsonrpc="2.0", method=method)
        if params is not None:
            msg["params"] = params
        if request:
            serial += 1
            msg["id"] = serial
        body = json.dumps(msg).encode()
        server.stdin.write(f'Content-Length: {len(body)}\r\n\r\n'.encode() + body)
        server.stdin.flush()
        if request:
            while True:
                reply = read()
                if reply.get("id") == serial:
                    assert "error" not in reply, reply
                    return reply["result"]

    def read():
        headers = {}
        while (line := server.stdout.readline()) != b'\r\n':
            assert line, "unexpected EOF"
            key, value = line.split(b':', 1)
            headers[key.lower()] = value.strip()
        msg = json.loads(server.stdout.read(int(headers[b'content-length'])))
        if msg.get("method") == "textDocument/publishDiagnostics":
            p = msg["params"]
            diagnostics[p["uri"]] = p["diagnostics"]
        return msg

    def wait(path):
        while path.as_uri() not in diagnostics:
            read()
        return diagnostics[path.as_uri()]

    def opened(path, text):
        path.write_text(text)
        send("textDocument/didOpen", dict(textDocument=dict(
            uri=path.as_uri(), text=text, languageId="naxus", version=1)))
        return wait(path)

    def query(kind, file, text, marker):
        prefix, suffix = marker.split('|')
        before = text[:text.index(prefix + suffix) + len(prefix)]
        pos = dict(line=before.count('\n'),
                   character=len(before.split('\n')[-1].encode("utf-16-le")) // 2)
        return send("textDocument/" + kind,
                    dict(textDocument=dict(uri=file.as_uri()), position=pos), True)

    send("initialize", dict(capabilities={}, rootUri=root.as_uri()), True)
    send("initialized", {})
    file = root / "src/main.nx"
    text = file.read_text()
    errors = opened(file, text)
    assert not errors, errors
    if queries:
        for document, marker, target, word in queries:
            contents = document.read_text()
            if document.as_uri() not in diagnostics:
                assert not opened(document, contents)
            answer = query("definition", document, contents, marker)
            source = target.read_text()
            start = "struct " if "struct " + word + " {" in source else "class "
            offset = source.index(word, source.index(start))
            line = source[:offset].count("\n")
            col = len(source[:offset].split("\n")[-1])
            assert len(answer) == 1, (marker, answer)
            assert Path(unquote(urlparse(answer[0]["uri"]).path)) == target, answer
            assert answer[0]["range"] == dict(start=dict(line=line, character=col),
                                              end=dict(line=line, character=col + len(word))), answer
        send("shutdown", None, True)
        send("exit", None)
        return

    def verify(version):
        for team in "ab":
            selected = version if team == "a" else "1.2.3"
            target = root / f".naxus/packages/@team-{team}/storage/{selected}/storage.nxi"
            if workspace:
                target = root.parent / f".naxus/out/store-{team}/debug/store-{team}.nxi"
            assert not target.stat().st_mode & 0o222
            source = target.read_text()
            for marker, word in [(f"St|orage as Type{team}", "Storage"),
                                 (f"{team}: Ty|pe{team}", "Storage"),
                                 (f"this.{team}.v|alue", "value"),
                                 (f"I|tem as Row{team}", "Item"),
                                 (f"item{team}: Ro|w{team}", "Item")]:
                answer = query("definition", file, text, marker)
                offset = source.index(word, source.index("struct " if word == "Item" else "class "))
                line = source[:offset].count("\n")
                col = len(source[:offset].split("\n")[-1])
                assert len(answer) == 1, (marker, answer)
                assert Path(unquote(urlparse(answer[0]["uri"]).path)) == target, answer
                assert answer[0]["range"] == dict(start=dict(line=line, character=col),
                                                  end=dict(line=line, character=col + len(word))), answer
    verify("1.2.3")
    lines = text.splitlines(keepends=True)
    text = "".join([lines[1], lines[0], *lines[2:]])
    diagnostics.clear()
    send("textDocument/didChange", dict(textDocument=dict(uri=file.as_uri(), version=2),
                                        contentChanges=[dict(text=text + "class {")]))
    assert wait(file)
    diagnostics.clear()
    send("textDocument/didChange", dict(textDocument=dict(uri=file.as_uri(), version=3),
                                        contentChanges=[dict(text=text)]))
    assert not wait(file)
    verify("1.2.3")
    if not workspace and root.name == "ab":
        folder = root.parent / "mirror/@team-a/storage"
        dep = folder / "1.2.4"
        shutil.copytree(folder / "1.2.3", dep)
        (dep / "naxus.toml").write_text('name="storage"\nversion="1.2.4"\n')
        shutil.copytree(root.parent / "authors/a/src", dep / "src")
        source = dep / "src/storage.nx"
        source.write_text(source.read_text().replace("return 11", "return 33"))
        lock = root / "naxus.lock"
        previous = lock.read_bytes()
        cli(root, "update", "--from", str(root.parent / "mirror"), error="public definition mismatch")
        assert lock.read_bytes() == previous
        build_definition(dep)
        cli(root, "update", "--from", str(root.parent / "mirror"))
        saved = lock.read_text()
        lock.write_text("invalid lock\n")
        diagnostics.clear()
        send("workspace/didChangeWatchedFiles",
             dict(changes=[dict(uri=lock.as_uri(), type=2)]))
        assert wait(file)
        lock.write_text(saved)
        diagnostics.clear()
        send("workspace/didChangeWatchedFiles",
             dict(changes=[dict(uri=(root / "naxus.lock").as_uri(), type=2)]))
        assert not wait(file)
        verify("1.2.4")
        assert cli(root, "run") == "33\n22"
        receipt = root / ".naxus/packages/@team-a/storage/1.2.4/storage.nxi.inputs"
        original = receipt.read_text()
        assert "naxus-abi-2" in original
        receipt.chmod(0o644)
        receipt.write_text(original.replace("naxus-abi-2", "naxus-abi-1"))
        cli(root, "check", error="incompatible native target or ABI")
        diagnostics.clear()
        send("workspace/didChangeWatchedFiles",
             dict(changes=[dict(uri=lock.as_uri(), type=2)]))
        assert wait(file)
        receipt.write_text(original)
        diagnostics.clear()
        send("workspace/didChangeWatchedFiles",
             dict(changes=[dict(uri=lock.as_uri(), type=2)]))
        assert not wait(file)
        verify("1.2.4")
    send("shutdown", None, True)
    send("exit", None)


def cli(path, *args, error=None):
    result = subprocess.run([sdk / "bin/naxus", *args], cwd=path, text=True,
                            capture_output=True, timeout=20)
    assert result.returncode == (1 if error else 0), result
    if error:
        assert error in result.stdout, result
    return result.stdout.strip()


def build_definition(dep, package="storage"):
    api = package + ".nxi"
    cli(dep, "build")
    assert not (dep / "out/debug" / api).stat().st_mode & 0o222
    cli(dep, "build")
    for name in [api, api + ".inputs", api + ".o"]:
        (dep / "out/debug" / name).replace(dep / name)
    for suffix in (".ll", ".sources"):
        (dep / "out/debug" / (api + suffix)).unlink()
    (dep / "out/debug").rmdir()
    shutil.rmtree(dep / "src")
    (dep / "out").rmdir()


def packages(top):
    for i, team in enumerate("ab", 1):
        dep = top / f"mirror/@team-{team}/storage/1.2.3"
        (dep / "src").mkdir(parents=True)
        (dep / "naxus.toml").write_text('name="storage"\nversion="1.2.3"\n')
        (dep / "src/main.nx").write_text("""import { Module } from '@naxus/app';
import { Storage } from './storage.nx';
import { Item } from './item.nx';
@Module({ exports: [Storage, Item] })
class StorageModule {}
""")
        (dep / "src/item.nx").write_text("struct Item { label: string; }\n")
        (dep / "src/storage.nx").write_text(
            "import { Item } from './item.nx';\n"
            "class Storage { value(): int { return " + str(11 * i) + "; } "
            'item(): Item { return new Item { label: "test" }; } }\n')
        shutil.copytree(dep / "src", top / f"authors/{team}/src")
        build_definition(dep)


def consumer(top, order, mismatch=False):
    app = top / order
    (app / "src").mkdir(parents=True)
    (app / "naxus.toml").write_text(
        'name="demo"\nversion="1"\n[dependencies]\n"@team-a/storage"="1.2.3"\n"@team-b/storage"="1.2.3"\n')
    if order == "ab":
        manifest = app / "naxus.toml"
        manifest.write_text(manifest.read_text().replace('storage"="1.2.3"', 'storage"="^1.2.3"', 1))
    imports = "".join(f"import {{ Storage as Type{t}, Item as Row{t} }} from '@team-{t}/storage';\n"
                      for t in order[:2])
    (app / "src/main.nx").write_text(imports + """class App {
  constructor(private a: Typea, private b: Typeb) {}
  run() {
    let itema: Rowa = this.a.item();
    let itemb: Rowb = this.b.item();
    console.log(this.a.value());
    console.log(this.b.value());
    return 0.0;
  }
}
""")
    if mismatch:
        cli(app, "install", "--from", str(top / "mirror"), error="public definition mismatch")
        assert not (app / "naxus.lock").exists()
        return
    cli(app, "install", "--from", str(top / "mirror"))
    assert cli(app, "run") == "11\n22"
    navigate(app)


def alternate_origin(top):
    for origin, teams, expected in [("primary", "ab", "11\n22"), ("alternate", "ba", "22\n11")]:
        registry = top / origin
        for name, source in zip("ab", teams):
            shutil.copytree(top / f"mirror/@team-{source}/storage/1.2.3",
                            registry / f"@team-{name}/storage/1.2.3")
        (registry / ".naxus-registry").write_text(origin + "\n")
        app = top / ("from-" + origin)
        shutil.copytree(top / "ba/src", app / "src")
        shutil.copyfile(top / "ba/naxus.toml", app / "naxus.toml")
        cli(app, "install", "--registry", registry)
        assert (app / "naxus.lock").read_text().splitlines()[0].endswith(" " + origin)
        assert cli(app, "run") == expected
        navigate(app)
        main = app / "src/main.nx"
        main.write_text(main.read_text().replace("Storage as Typea", "Storage").replace("Storage as Typeb", "Storage"))
        cli(app, "check", error="ambiguous import")


def forwarded(top):
    # Each facade owns only its export list. Definition jumps must reach
    # the original package even when the application imports only facades.
    for team in "ab":
        name = f"via-{team}"
        folder = top / "mirror" / name / "1.0.0"
        (folder / "src").mkdir(parents=True)
        (folder / "naxus.toml").write_text(
            f'name="{name}"\nversion="1.0.0"\n[dependencies]\n"@team-{team}/storage"="1.2.3"\n')
        (folder / "src/main.nx").write_text(
            "import { Module } from '@naxus/app';\n"
            f"import {{ Storage as S, Item as I }} from '@team-{team}/storage';\n"
            "@Module({ exports: [S, I] }) class Facade {}\n")
        cli(folder, "install", "--from", str(top / "mirror"))
        cli(folder, "build")
        for suffix in ("", ".o", ".inputs"):
            filename = f"{name}.nxi{suffix}"
            (folder / "out/debug" / filename).replace(folder / filename)
        for subdir in ("src", ".naxus", "out"):
            shutil.rmtree(folder / subdir)
        (folder / "naxus.lock").unlink()
    app = top / "forwarded"
    (app / "src").mkdir(parents=True)
    (app / "naxus.toml").write_text(
        'name="demo"\nversion="1"\n[dependencies]\nvia-a="1"\nvia-b="1"\n')
    original = (top / "ba/src/main.nx").read_text()
    main = app / "src/main.nx"
    source = original.replace("@team-a/storage", "via-a").replace("@team-b/storage", "via-b")
    main.write_text(source)
    cli(app, "install", "--from", str(top / "mirror"))
    assert cli(app, "run") == "11\n22"
    navigate(app)
    main.write_text(source.replace("itema: Rowa", "itema: Rowb"))
    error = cli(app, "check", error="が一致しません")
    assert "via-a/Item" in error and "via-b/Item" in error and "nxrow_" not in error, error


def colliding_aliases(top):
    # The local name First is also a distinct exported name from row.
    mirror = top / "mirror"
    row = mirror / "row/1.0.0"
    (row / "src").mkdir(parents=True)
    (row / "naxus.toml").write_text('name="row"\nversion="1.0.0"\n')
    (row / "src/main.nx").write_text("""import { Module } from '@naxus/app';
import { First } from './first.nx';
@Module({ exports: [First] }) class RowModule {}
""")
    (row / "src/first.nx").write_text("struct First { label: string; }\n")
    build_definition(row, "row")
    deps = '[dependencies]\n"@team-a/storage"="1.2.3"\n"@team-b/storage"="1.2.3"\nrow="1"\n'
    views = []
    for version, order in (("1.0.0", ("First", "Second")), ("1.1.0", ("Second", "First"))):
        for name, cls in (("compare", "Compare"), ("facade", "Facade")):
            lib = mirror / name / version
            (lib / "src").mkdir(parents=True)
            requirements = deps if name == "compare" else f'[dependencies]\ncompare="{version}"\n'
            (lib / "naxus.toml").write_text(f'name="{name}"\nversion="{version}"\n' + requirements)
            path = "./compare.nx" if name == "compare" else "compare"
            (lib / "src/main.nx").write_text("import { Module } from '@naxus/app';\n"
                f"import {{ Compare }} from '{path}';\n@Module({{ exports: [Compare] }}) class {cls}Module {{}}\n")
            if name == "compare":
                (lib / "src/compare.nx").write_text("""import { Item as First } from '@team-a/storage';
import { Item as Second } from '@team-b/storage';
import { First as Third } from 'row';
class Compare {
  title(a: %s, b: %s, c: Third): string { return a.label + b.label + c.label; }
}
""" % order)
            cli(lib, "install", "--from", str(mirror))
            build_definition(lib, name)
            shutil.rmtree(lib / ".naxus")
            (lib / "naxus.lock").unlink()
        views.append((lib / "facade.nxi").read_text())
    assert views[0] != views[1], views
    app = top / "triple"
    (app / "src").mkdir(parents=True)
    (app / "naxus.toml").write_text('name="demo"\nversion="1"\n' + deps + 'facade="1.0.0"\n')
    main = app / "src/main.nx"
    source = """import { Compare } from 'facade';
import { Item as A } from '@team-a/storage';
import { Item as B } from '@team-b/storage';
import { First as C } from 'row';
class App {
  constructor(private cmp: Compare) {}
  run() {
    let a: A = new A { label: "a" };
    let b: B = new B { label: "b" };
    let c: C = new C { label: "c" };
    console.log(this.cmp.title(a, b, c));
    return 0.0;
  }
}
"""
    main.write_text(source)
    cli(app, "install", "--from", str(mirror))
    depot = app / ".naxus/packages"
    for text in (source, "\n".join(reversed(source.splitlines()[:4])) + "\nclass App" + source.split("class App")[1]):
        main.write_text(text)
        assert cli(app, "run") == cli(app, "run", "--release") == "abc"
        navigate(app, queries=[
            (main, "a: |A", depot / "@team-a/storage/1.2.3/storage.nxi", "Item"),
            (main, "b: |B", depot / "@team-b/storage/1.2.3/storage.nxi", "Item"),
            (main, "c: |C", depot / "row/1.0.0/row.nxi", "First"),
            (main, "this.cmp.t|itle", depot / "compare/1.0.0/compare.nxi", "title")])
    main.write_text(source.replace("title(a, b, c)", "title(c, b, c)"))
    cli(app, "check", error="型が合いません")


def identical_units(top):
    # The object is shared, the two declaration locations must stay distinct.
    for team in "ab":
        shutil.copytree(top / "mirror/@team-b/storage/1.2.3",
                        top / f"identical/@team-{team}/storage/1.2.3")
    app = top / "same"
    shutil.copytree(top / "ba/src", app / "src")
    shutil.copyfile(top / "ba/naxus.toml", app / "naxus.toml")
    cli(app, "install", "--from", str(top / "identical"))
    assert cli(app, "run") == "22\n22"
    navigate(app)


def workspace(top):
    ws = top / "workspace"
    app = ws / "demo"
    shutil.copytree(top / "ab/src", app / "src")
    (ws / "naxus.workspace.toml").write_text(
        '[packages]\ndemo="demo"\nstore-a="store-a"\nstore-b="store-b"\n')
    (app / "naxus.toml").write_text('name="demo"\nversion="1"\n[dependencies]\n'
        '"@team-a/storage"="workspace:store-a"\n"@team-b/storage"="workspace:store-b"\n')
    for team in "ab":
        dep = ws / f"store-{team}"
        shutil.copytree(top / f"authors/{team}/src", dep / "src")
        (dep / "naxus.toml").write_text(f'name="store-{team}"\nversion="1.2.3"\n')
    for team in "ab":
        cli(ws / f"store-{team}", "build")
    assert cli(app, "run") == "11\n22"
    navigate(app, True)


def original_cases(top):
    for order, package, code in [("ab", "storage", "Storage"), ("ba", "storage", "Storage"),
                                 ("ab", "warehouse", "Storage"), ("ab", "storage", "Backup")]:
        base = top / f"{order}-{package}-{code}"
        app = base / "client"
        (app / "src").mkdir(parents=True)
        (app / "naxus.toml").write_text(
            'name="demo"\nversion="1"\n[dependencies]\n"@team-a/storage"="1"\n'
            f'"@team-b/{package}"="1"\n')
        queries = []
        imports = {}
        for team, name, cls, service, result in (("a", "storage", "Storage", "First", 11),
                                                  ("b", package, code, "Second", 22)):
            key = f"@team-{team}/{name}"
            dep = base / f"mirror/{key}/1.2.3"
            (dep / "src").mkdir(parents=True)
            (dep / "naxus.toml").write_text(f'name="{name}"\nversion="1.2.3"\n')
            (dep / "src/main.nx").write_text("import { Module } from '@naxus/app';\n"
                f"import {{ {cls} }} from './{cls.lower()}.nx';\n"
                f"@Module({{ exports: [{cls}] }}) class Library {{}}\n")
            implementation = dep / f"src/{cls.lower()}.nx"
            implementation.write_text(f"class {cls} {{ value(): int {{ return {result}; }} }}\n")
            navigate(dep, queries=[(dep / "src/main.nx", f"{{ |{cls} }}", implementation, cls)])
            build_definition(dep, name)
            local = app / f"src/{service.lower()}.nx"
            local.write_text(f"import {{ {cls} }} from '{key}';\nclass {service} {{\n"
                             f"  constructor(private storage: {cls}) {{}}\n"
                             "  value(): int { return this.storage.value(); }\n}\n")
            imports[team] = f"import {{ {service} }} from './{local.name}';\n"
            target = app / f".naxus/packages/{key}/1.2.3/{name}.nxi"
            queries.extend([(local, f"{{ |{cls} }}", target, cls),
                            (local, f"storage: |{cls}", target, cls),
                            (local, "this.storage.v|alue", target, "value")])
        (app / "src/main.nx").write_text("".join(imports[t] for t in order) + """class App {
  constructor(private a: First, private b: Second) {}
  run() { console.log(this.a.value()); console.log(this.b.value()); return 0.0; }
}
""")
        cli(app, "install", "--from", str(base / "mirror"))
        cli(app, "check")
        assert cli(app, "run") == cli(app, "run", "--release") == "11\n22"
        navigate(app, queries=queries)


def navigate(app, local=False, queries=None):
    with subprocess.Popen([sdk / "bin/naxus-lsp"], cwd=app, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as server:
        try:
            exercise(server, app, local, queries)
            server.stdin.close()
            assert server.wait(timeout=5) == 0
        finally:
            if server.poll() is None:
                server.kill()


if __name__ == "__main__":
    signal.alarm(120)
    sdk = Path(sys.argv[1]).resolve()
    with TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        original_cases(root)
        packages(root)
        colliding_aliases(root)
        for order in ["ab", "ba"]:
            consumer(root, order)
        workspace(root)
        alternate_origin(root)
        forwarded(root)
        identical_units(root)
        stale = root / "mirror/@team-b/storage/1.2.3/storage.nxi"
        stale.chmod(0o644)
        stale.write_text(stale.read_text().replace("value(): int", "value(): string"))
        consumer(root, "ab-stale", mismatch=True)
    print("Scoped alias definitions, import order and stale interface rejection passed")
