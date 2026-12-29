"""Exercise typed package boundaries through the SDK and the allocation tracker."""
import os
from pathlib import Path
from publication_fixture import approve
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from instrument import instrument

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = Path(__file__).resolve().parent / "fixtures/native-values"
EXPECTED = "こんにちは世界\n42\nこんにちは世界\n本\n99\nこんにちは世界\n初期\n更新\n123\n3.5\n追加\n"


def run(folder, *args, error=None, env=None):
    p = subprocess.run(args, cwd=folder, env=env, text=True, capture_output=True, timeout=60)
    if error:
        assert p.returncode == 1 and error in p.stdout + p.stderr, p
    else:
        assert p.returncode == 0, (args, p.stdout[:500], p.stderr[:500])
    return p


def track(cli, app, library):
    # Instrument both sides separately. The regular SDK tests below link
    # only the installed object and never expose the producer IR to the app.
    client = app / "client.ll"
    run(app, cli, "compile", "src/main.nx", "-o", client)
    for ir in (library, client):
        run(app, "llvm-as", ir, "-o", os.devnull)
        instrument(ir)
    for opt in ("-O0", "-O2"):
        binary = app / "tracked"
        run(ROOT, "xcrun", "clang", "-Wno-override-module", opt, "-fsanitize=address",
            "-DNX_ALLOC_PROFILE", "-include", "scripts/track-alloc.h", "scripts/track-alloc.c",
            library, client, "runtime/naxus_rt.c", "runtime/naxus_list.c", "runtime/naxus_map.c",
            "-o", binary)
        env = os.environ.copy()
        env.pop("NX_FAIL_AT", None)
        p = run(app, binary, env=env)
        assert p.stdout == EXPECTED and p.stderr.endswith("remaining=0 live=0\n"), p
        count = int(re.search(r"allocations=(\d+)", p.stderr)[1])
        assert count > 10
        for i in range(1, count + 1):
            env["NX_FAIL_AT"] = str(i)
            p = run(app, binary, env=env, error="OutOfMemoryError")
            assert p.stderr.endswith("remaining=0 live=0\n"), (i, p)
        print(opt, count, "allocation failures unwound across the package boundary")


def exercise(cli, root):
    workspace = root / "workspace"
    shutil.copytree(FIXTURE, workspace)
    (workspace / "naxus.workspace.toml").write_text('[packages]\ncatalog="catalog"\nshop="shop"\n')
    shop = workspace / "shop"
    manifest = shop / "naxus.toml"
    manifest.write_text(manifest.read_text().replace('catalog="1"', 'catalog="workspace:catalog"'))
    assert run(shop, cli, "run").stdout == EXPECTED
    lib = workspace / "catalog"
    registry = root / "registry"
    (registry / "catalog").mkdir(parents=True)
    (registry / ".naxus-registry").write_text("values\n")
    run(lib, cli, "build", "--release")
    run(lib, cli, *approve(lib, registry))
    release = registry / "catalog/1.0.0"
    assert {p.name for p in release.iterdir()} == {
        "catalog.nxi", "catalog.nxi.o", "catalog.nxi.inputs", "naxus.toml"}
    api = (release / "catalog.nxi").read_text()
    for signature in ("struct Book {", "struct Shelf {", "names: List<string>;",
                      "books(book: Book): List<Book>;", "find(data: Map<string, string>): string;"):
        assert signature in api, api
    assert "return " not in api
    library = root / "library.ll"
    shutil.copyfile(workspace / ".naxus/out/catalog/release/catalog.nxi.ll", library)
    store = lib / "src/store.nx"
    source = store.read_text()
    store.write_text(source.rstrip()[:-1] + "shelves(): List<Shelf> { return new List<Shelf> {}; }\n}\n")
    run(lib, cli, "check")
    run(lib, cli, "build")
    for change, error in [
        ("bad(m: Map<string, int>): Map<string, int> { return m; }", "expected new local map"),
        ("bad(xs: List<string>): List<string> { return xs; }", "expected new local list"),
        ("bad(xs: List<Shelf>): List<Shelf> { return xs; }", "expected new local list"),
    ]:
        store.write_text(source.rstrip()[:-1] + change + "\n}\n")
        run(lib, cli, "check", error=error)
        run(lib, cli, "build", error=error)
    shutil.rmtree(workspace)
    app = root / "consumer"
    shutil.copytree(FIXTURE / "shop", app)
    run(app, cli, "install", "--registry", registry)
    assert not (app / ".naxus/packages/catalog/1.0.0/src").exists()
    run(app, cli, "check")
    for args in ([], ["--release"]):
        assert run(app, cli, "run", *args).stdout == EXPECTED
    track(cli, app, library)
    # A service may return an inferred record without exposing its name
    # in the consumer's import list.
    entry = app / "src/main.nx"
    saved = entry.read_text()
    entry.write_text("""import { Store } from 'catalog';
class App {
  constructor(private store: Store) {}
  run() { let book = this.store.make("推論"); console.log(book.title); return 0.0; }
}""")
    assert run(app, cli, "run").stdout == "推論\n"
    original = saved
    for before, after in (("total(ns)", "total(xs)"), ("count(counts)", "count(index)"),
                          ("read(book)", "read(greeting)")):
        entry.write_text(original.replace(before, after))
        run(app, cli, "check", error="型が合いません")
    # Identical objects must not make records from two packages interchangeable.
    for scope in ("a", "b"):
        shutil.copytree(release, root / f"mirror/@{scope}/catalog/1.0.0")
    other = root / "scopes"
    (other / "src").mkdir(parents=True)
    (other / "naxus.toml").write_text('name="demo"\nversion="1"\n[dependencies]\n'
                                      '"@a/catalog"="1"\n"@b/catalog"="1"\n')
    two = """import { Store as First, Book as A } from '@a/catalog';
import { Store as Second, Book as B } from '@b/catalog';
class App {
  constructor(private a: First, private b: Second) {}
  run() {
    let left: A = this.a.make("left");
    let right: B = this.b.make("right");
    console.log(this.a.read(left));
    console.log(this.b.read(right));
    return 0.0;
  }
}"""
    main = other / "src/main.nx"
    main.write_text(two)
    run(other, cli, "install", "--from", root / "mirror")
    assert run(other, cli, "run").stdout == "left\nright\n"
    main.write_text(two.replace("this.b.read(right)", "this.b.read(left)"))
    run(other, cli, "check", error="型が合いません")


def external_records(cli, root):
    # The two copies of the catalog contain identical code. Both are used
    # by a third package under aliases, then installed at different paths.
    mirror = root / "mirror"
    lib = root / "compare"
    (lib / "src").mkdir(parents=True)
    (lib / "naxus.toml").write_text('name="compare"\nversion="1.0.0"\n[dependencies]\n'
                                    '"@a/catalog"="1"\n"@b/catalog"="1"\n')
    (lib / "src/main.nx").write_text("""import { Module } from '@naxus/app';
import { Compare } from './compare.nx';
@Module({ exports: [Compare] }) class CompareModule {}
""")
    (lib / "src/compare.nx").write_text("""import { Book as A } from '@a/catalog';
import { Book as B } from '@b/catalog';
class Compare {
  titles(left: A, right: B): string { return left.title + right.title; }
  pick(items: List<B>): B { return items[0]; }
}
""")
    run(lib, cli, "install", "--from", mirror)
    run(lib, cli, "build")
    folder = mirror / "compare/1.0.0"
    folder.mkdir(parents=True)
    shutil.copyfile(lib / "naxus.toml", folder / "naxus.toml")
    for suffix in ("", ".o", ".inputs"):
        filename = "compare.nxi" + suffix
        shutil.copyfile(lib / "out/debug" / filename, folder / filename)
    api = (folder / "compare.nxi").read_text()
    for name, dep in (("Book_", "@a/catalog"), ("Book", "@b/catalog")):
        assert f"// type {name} = Book from {dep}" in api, api
    assert str(root) not in api
    # Aliases are local. The first one can even have the other type's name.
    impl = lib / "src/compare.nx"
    aliased = re.sub(r"\bA\b", "Book_", re.sub(r"\bB\b", "Book", impl.read_text()))
    impl.write_text(aliased.replace("Book as Book }", "Book }"))
    run(lib, cli, "build")
    assert (lib / "out/debug/compare.nxi").read_text() == api
    app = root / "reader-ab"
    (app / "src").mkdir(parents=True)
    (app / "naxus.toml").write_text('name="reader-ab"\nversion="1"\n[dependencies]\n'
                                    '"@b/catalog"="1"\ncompare="1"\n"@a/catalog"="1"\n')
    entry = app / "src/main.nx"
    source = """import { Compare } from 'compare';
import { Book as Left } from '@a/catalog';
import { Book as Right } from '@b/catalog';
class App {
  constructor(private compare: Compare) {}
  run() {
    let left = new Left { title: "左", count: 10 };
    let right = new Right { title: "右", count: 20 };
    let items = new List<Right> {};
    items.add(right);
    let item: Right = this.compare.pick(items);
    console.log(this.compare.titles(left, item));
    return 0.0;
  }
}
"""
    entry.write_text(source)
    run(app, cli, "install", "--from", mirror)
    for flags in ([], ["--release"]):
        assert run(app, cli, "run", *flags).stdout == "左右\n"
    for bad, reason in ((source.replace("titles(left, item)", "titles(item, left)"), "型が合いません"),
                        (source.replace("item: Right", "item: Left"), "が一致しません")):
        entry.write_text(bad)
        error = run(app, cli, "check", error=reason).stdout
        assert "@a/catalog/Book" in error and "@b/catalog/Book" in error and "nxrow_" not in error, error


def records_only(cli, root):
    lib = root / "data"
    (lib / "src").mkdir(parents=True)
    (lib / "naxus.toml").write_text('name="data"\nversion="1.0.0"\n')
    (lib / "src/main.nx").write_text("""import { Module } from '@naxus/app';
import { Book } from './book.nx';
@Module({ exports: [Book] }) class DataModule {}""")
    shutil.copyfile(FIXTURE / "catalog/src/book.nx", lib / "src/book.nx")
    registry = root / "registry"
    (registry / "data").mkdir()
    run(lib, cli, "build")
    run(lib, cli, *approve(lib, registry))
    assert not (registry / "data/1.0.0/src").exists()
    app = root / "reader"
    (app / "src").mkdir(parents=True)
    (app / "naxus.toml").write_text('name="reader"\nversion="1"\n[dependencies]\ndata="1"')
    (app / "src/main.nx").write_text("""import { Book as Volume } from 'data';
class App {
  run() { let book = new Volume { title: "読書", count: 2 }; console.log(book.title); return 0.0; }
}""")
    run(app, cli, "install", "--registry", registry)
    assert run(app, cli, "run").stdout == "読書\n"


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        cli = Path(sys.argv[1]).resolve() / "bin/naxus"
        exercise(cli, Path(tmp).resolve())
        records_only(cli, Path(tmp).resolve())
        external_records(cli, Path(tmp).resolve())
    print("Workspace and source-free Native packages passed typed value and ownership checks")
