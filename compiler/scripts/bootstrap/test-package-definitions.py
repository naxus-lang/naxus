"""Check same-name package declarations via actual SDK stdio LSP requests."""
import json
from pathlib import Path
import signal
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlparse


def exercise(server, root, workspace=False):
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
        assert "naxus-abi-1" in original
        receipt.chmod(0o644)
        receipt.write_text(original.replace("naxus-abi-1", "naxus-abi-2"))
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


def build_definition(dep):
    cli(dep, "build")
    assert not (dep / "out/debug/storage.nxi").stat().st_mode & 0o222
    cli(dep, "build")
    for name in ["storage.nxi", "storage.nxi.inputs", "storage.nxi.o"]:
        (dep / "out/debug" / name).replace(dep / name)
    (dep / "out/debug/storage.nxi.ll").unlink()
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


def navigate(app, local=False):
    with subprocess.Popen([sdk / "bin/naxus-lsp"], cwd=app, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as server:
        try:
            exercise(server, app, local)
            server.stdin.close()
            assert server.wait(timeout=5) == 0
        finally:
            if server.poll() is None:
                server.kill()


if __name__ == "__main__":
    signal.alarm(60)
    sdk = Path(sys.argv[1]).resolve()
    with TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        packages(root)
        for order in ["ab", "ba"]:
            consumer(root, order)
        workspace(root)
        identical_units(root)
        stale = root / "mirror/@team-b/storage/1.2.3/storage.nxi"
        stale.chmod(0o644)
        stale.write_text(stale.read_text().replace("value(): int", "value(): string"))
        consumer(root, "ab-stale", mismatch=True)
    print("Scoped alias definitions, import order and stale interface rejection passed")
