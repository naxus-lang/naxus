"""Compare the compiler's actual inputs on warm and fresh builds."""
from hashlib import sha256
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

from publication_cases import author, invoke


def exercise(sdk, root, layout, module):
    project = root / "books"
    book, duplicate = author(project, layout)
    src = project / layout
    main = src / "main.nx"
    reader = src / "reader.nx"
    items = duplicate.parent
    # Module builds persist syntax for workspace members. The direct IR
    # shortcut belongs to compile, so exercise that path separately too.
    if module:
        (root / "naxus.workspace.toml").write_text('[packages]\nbooks="books"\n')
        storage = root / ".naxus"
        cache = storage / "cache/books"
        output = storage / "out/books/debug/books.nxi"
        args = ("build", "--explain-cache")
    else:
        main.write_text("import { Reader } from './reader.nx';\n"
                        "class App { constructor(private r: Reader) {} run() { console.log(this.r.value()); return 0.0; } }\n")
        storage = project / ".naxus"
        cache = storage / "cache/self"
        output = root / "app.ll"
        args = ("compile", main, "--incremental", "--explain-cache", "-o", output)

    def product(expected):
        if module:
            inventory = output.with_suffix(".nxi.sources").read_text().splitlines()
            assert sorted(inventory) == sorted(str(p.relative_to(project)) for p in expected), inventory
            return inventory, output.read_bytes(), output.with_suffix(".nxi.inputs").read_bytes()
        # SourceFingerprint writes a context, (path, body) hashes and the IR
        # hash. An unused wildcard member may leave the IR unchanged.
        key = (cache / "key").read_text()
        assert len(key) == 128 * (1 + len(expected)), (key, expected)
        paths = [key[i:i + 64] for i in range(64, len(key) - 64, 128)]
        assert sorted(paths) == sorted(sha256(str(p).encode()).hexdigest() for p in expected), paths
        return key, output.read_bytes()

    def compare(label, *members, diagnostic=()):
        expected = [main, reader, book, *members]
        assert (cache / "syntax").is_file()
        before = output.read_bytes()
        code = int(bool(diagnostic))
        warm = invoke(sdk, project, *args, code=code)
        assert "syntax skipped" not in warm and not (cache / "inputs").exists(), (label, warm)
        if diagnostic:
            assert all(str(part) in warm.splitlines() for part in diagnostic), warm
            assert output.read_bytes() == before
        else:
            assert re.search(r"syntax reused [1-9]", warm), (label, warm)
            current = product(expected)

        # Keep canonical paths identical, including the paths in diagnostics.
        # Restore only the incremental series for the following edit.
        with TemporaryDirectory(dir=root) as temporary:
            saved = Path(temporary)
            storage.rename(saved / "prior")
            if not module:
                output.rename(saved / "prior.ll")
            try:
                fresh = invoke(sdk, project, *args, code=code)
                if diagnostic:
                    assert warm == fresh and not output.exists(), (warm, fresh)
                else:
                    assert current == product(expected), (label, warm, fresh)
            finally:
                if storage.exists():
                    storage.rename(saved / "fresh")
                (saved / "prior").rename(storage)
                if not module:
                    (saved / "prior.ll").replace(output)
        print("module" if module else "IR", layout or "flat", label, "matched fresh")

    invoke(sdk, project, *args)
    compare("empty")
    first = items / "first.nx"
    first.write_text("class First {}\n")
    compare("first addition", first)
    second = items / "second.nx"
    second.write_text("class Second {}\n")
    compare("second addition", first, second)
    moved = first.rename(items / "renamed.nx")
    compare("filename only", diagnostic=("expected", moved, "Renamed"))
    moved.write_text("class Renamed {}\n")
    compare("rename", moved, second)
    second.unlink()
    compare("deletion", moved)
    for suffix in ("test.nx", "spec.nx", "txt"):
        (items / ("broken." + suffix)).write_text("class Incomplete {")
        compare("excluded " + suffix, moved)
    duplicate.write_text(book.read_text())
    compare("duplicate", diagnostic=("duplicate", "Book", duplicate, book))
    duplicate.unlink()
    compare("recovery", moved)
    moved.unlink()
    compare("last deletion")

    if not module:
        wildcard = reader.read_text()
        reader.write_text(wildcard.replace("import * from './items';\n", ""))
        invoke(sdk, project, *args)
        expected = product([main, reader, book])
        # The same duplicate is irrelevant until the directory import returns.
        duplicate.write_text(book.read_text())
        hit = invoke(sdk, project, *args)
        assert "syntax skipped inputs verified" in hit and "semantic skipped IR hit" in hit, hit
        assert product([main, reader, book]) == expected
        reader.write_text(wildcard)
        rejected = invoke(sdk, project, *args, code=1)
        assert "duplicate\nBook" in rejected and str(duplicate) in rejected, rejected
        assert product([main, reader, book]) == expected
        print("IR", layout or "flat", "explicit imports verified directly")


def check_selection(sdk, tmp):
    for layout in ("", "src"):
        for module in (True, False):
            with TemporaryDirectory(dir=tmp) as folder:
                exercise(sdk, Path(folder).resolve(), layout, module)


if __name__ == "__main__":
    check_selection(Path(sys.argv[1]).resolve(), None)
