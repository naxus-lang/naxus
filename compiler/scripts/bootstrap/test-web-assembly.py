"""Exercise the SDK publisher. The test only observes products and injects faults."""
from hashlib import sha256
from pathlib import Path
import runpy
import sys
from tempfile import TemporaryDirectory

import route_guards

SCREENS = runpy.run_path(str(Path(__file__).with_name("test-web-screens.py")))
run, write = SCREENS["run"], SCREENS["write"]


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def verify(app, mode):
    out = app / "out" / mode
    root = out / ".naxus-web"
    files = snapshot(root)
    version = files.pop(".version").decode().splitlines()
    assert version.pop(0) == "web-set-v1 " + mode
    assert {name[1:]: digest for digest, name in (line.split() for line in version) if digest != "-"} == {
        k: sha256(data).hexdigest() for k, data in files.items()}
    assert files["native"] == (out / "demo").read_bytes()
    assert files["web-v1"] == (app / ".naxus/cache/self" / ("web-" + mode)).read_bytes()
    assert files["public/main.mjs"] == (out / "main.mjs").read_bytes()
    assert files["index.html"].count(b'<script type="module" src="/main.mjs"></script>') == 1
    assert ("main.mjs.map" in files) == (mode == "debug")
    if mode == "debug":
        assert files["main.mjs.map"] == (out / "main.mjs.map").read_bytes()
    pages = {line.split()[2] for line in files["web-v1"].decode().splitlines() if line.startswith("page ")}
    pages.discard("-")
    chunks = {name for name in files if name.startswith("public/screen-")}
    assert len(chunks) == len(pages) > 0, (chunks, pages)
    for name in chunks:
        digest = sha256(files[name]).hexdigest()
        assert name == f"public/screen-{digest}.mjs" and digest.encode() in files["public/main.mjs"]
    assert all(name in chunks or name in {"dto", "native", "web-v1", "index.html", "main.mjs.map",
                        "public/main.mjs", "public/img/box.png", "public/favicon.ico",
                        "public/site.css", "i18n/en.json"} for name in files), files.keys()
    return files


def exercise(sdk, app, mode):
    src = SCREENS["fixture"](app)
    write(app / "index.html", "\ufeff<!-- </body><app-root> -->" + SCREENS["HOST"])
    write(src / "main.nx", SCREENS["ROUTED"])
    write(src / "shell.html", SCREENS["OUTLET"])
    write(app / "public/site.css", "p { color: blue; }")
    write(app / "public/.hidden.css", "private")
    write(app / "public/notes.txt", "private")
    write(app / "public/other.mjs", "private")
    write(app / "i18n/en.json", '{"a":"Before"}')
    write(app / "i18n/notes.txt", "private")
    (app / "public/img").mkdir()
    for file in ("img/box.png", "favicon.ico"):
        (app / "public" / file).write_bytes(bytes(range(256)) * 23)
    (app / "public/link.css").symlink_to(app / "index.html")
    flags = ["--release"] if mode == "release" else []
    out = app / "out" / mode
    root = out / ".naxus-web"

    def build():
        run(sdk, app, "build", *flags)
        return verify(app, mode)

    first = build()
    assert b'--><!doctype html><body><script type="module" src="/main.mjs"></script><app-root>' in first["index.html"]
    receipt = out / ".main.mjs.naxus-sha256"
    old_stamp = receipt.read_bytes()
    for name in ("public/site.css", "public/img/box.png", "public/favicon.ico", "i18n/en.json"):
        assert first[name] == (app / name).read_bytes()
    before = (root / ".version").stat().st_mtime_ns
    assert first == build() and (root / ".version").stat().st_mtime_ns == before
    write(src / "home.html", "<p>Updated</p>")
    write(app / "i18n/en.json", '{"a":"After"}')
    (app / "public/site.css").unlink()
    updated = build()
    assert "public/site.css" not in updated and first["public/main.mjs"] != updated["public/main.mjs"]
    assert first["web-v1"].split(b"routes ")[1] == updated["web-v1"].split(b"routes ")[1]
    write(src / "app-routes.nx", SCREENS["TABLE"].replace("/next", "/changed"))
    final = build()
    assert updated["web-v1"].split(b"routes ")[1] != final["web-v1"].split(b"routes ")[1]
    run(sdk, app, "clean")
    assert not root.exists()
    assert final == build()

    # An old module with its own valid ownership receipt must still be
    # rejected. The last published set is unaffected by a failed build.
    good = snapshot(root)
    module = out / "main.mjs"
    stamp = receipt.read_bytes()
    module.write_bytes(first["public/main.mjs"])
    receipt.write_bytes(old_stamp)
    run(sdk, app, "build", *flags, error="inconsistent Web generation")
    assert snapshot(root) == good
    module.write_bytes(final["public/main.mjs"])
    receipt.write_bytes(stamp)
    assert final == build()

    def reject():
        prior = snapshot(out)
        run(sdk, app, "build", *flags, error="unmanaged output")
        run(sdk, app, "clean", error="unmanaged output")
        assert prior == snapshot(out)

    # The screen has a content-addressed URL. Substitute its prior body
    # at the current path to check the same mixed-generation failure.
    original, = [key for key in first if key.startswith("public/screen-")]
    current, = [key for key in final if key.startswith("public/screen-")]
    assert original != current
    for name in final:
        target = root / name
        saved = target.rename(app / "retained")
        reject()
        previous = first[original if name == current else name]
        if previous != final[name]:
            target.write_bytes(previous)
            reject()
            target.unlink()
        saved.rename(target)
    collision = app / current
    write(collision, "unrelated")
    run(sdk, app, "build", *flags, error="conflicts with generated module")
    assert collision.read_text() == "unrelated" and snapshot(root) == good
    collision.unlink()
    foreign = root / "public/extra.js"
    foreign.write_bytes(b"unmanaged")
    reject()
    foreign.unlink()
    foreign.symlink_to(app / "index.html")
    reject()
    foreign.unlink()
    assert final == build()
    # Faults in the *next* build must never disturb the published generation.
    host = app / "index.html"
    saved = host.rename(app / "retained")
    run(sdk, app, "build", *flags, error="missing <app-root>")
    assert snapshot(root) == good
    saved.rename(host)
    dictionary = app / "i18n/en.json"
    saved = dictionary.rename(app / "retained")
    dictionary.symlink_to(saved)
    run(sdk, app, "build", *flags, error="invalid dictionary")
    assert snapshot(root) == good
    dictionary.unlink()
    saved.rename(dictionary)
    assert final == build()
    write(app / "public/main.mjs", "collision")
    for args in (["check"], ["build", *flags]):
        run(sdk, app, *args, error="conflicts with generated module")
    assert final == verify(app, mode)
    print(mode, "staged Web set, incremental, clean, mixed/missing files and collisions passed", flush=True)


def guards(sdk, app):
    # Same nested pages, scopes and guards as the browser history test.
    # Use the production Web entry instead of its explicit comparison mounts.
    src = app / "src"
    route_guards.prepare(src)
    (src / "naxus.toml").unlink()
    write(app / "naxus.toml", SCREENS["MANIFEST"])
    write(app / "index.html", SCREENS["HOST"])
    write(src / "private-service.nx", 'class PrivateService { value(): string { return "OK"; } }')
    write(src / "main.nx", SCREENS["ROUTED"])
    for mode in ("debug", "release"):
        run(sdk, app, "build", *(["--release"] if mode == "release" else []))
        files = verify(app, mode)
        table = files["web-v1"].decode().split("\n", 6)[-1]
        assert "page 2 SettingsLayout client /settings\n" in table, table
        assert "page 3 Security server /settings/security\n" in table, table
        assert "route 5 /settings/security /settings/security\n" in table, table
        assert table.count(" /teams/:i0 /teams/:id\n") == 2, table
        for kind in ("canActivateChild", "canMatch", "canActivate", "canDeactivate"):
            assert " " + kind + " " in table, table
    print("Nested layouts and guards in production Web sets passed", flush=True)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Python assertions required")
    with TemporaryDirectory() as temp:
        for profile in ("debug", "release"):
            exercise(Path(sys.argv[1]).resolve(), Path(temp).resolve() / profile, profile)
        guards(Path(sys.argv[1]).resolve(), Path(temp).resolve() / "nested")
