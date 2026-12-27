"""Exercise the installed schema module without app sources, libpq or a database."""
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import sys

SCHEMA = """import { PgSchema } from '@naxus/schema/pg-schema';
import { SchemaColumn } from '@naxus/schema/schema-column';
import { SchemaKey } from '@naxus/schema/schema-key';

class App {
  constructor(private schema: PgSchema) {}

  run() {
    let columns = new List<SchemaColumn> {};
    let keys = new List<SchemaKey> {};
    columns.add(this.schema.column("Book", "id", "integer", false, "serial"));
    columns.add(this.schema.column("Book", "label", "text", false, ""));
    columns.add(this.schema.column("Book", "notes", "text", true, ""));
    columns.add(this.schema.column("Book", "keywords", "text[]", true, ""));
    columns.add(this.schema.column("Book", "shelf", "integer", false, ""));
    columns.add(this.schema.column("Book", "added", "timestamp(3)", false, "CURRENT_TIMESTAMP"));
    keys.add(this.schema.foreign("Book", "placed", "shelf", "Shelf", "id", "CASCADE", "CASCADE", "location", "books"));
    columns.add(this.schema.column("Shelf", "id", "integer", false, ""));
    keys.add(this.schema.key("Shelf", "shelf_pk", "primary", "id", ""));
    keys.add(this.schema.key("Book", "book_pk", "primary", "id", ""));
    keys.add(this.schema.key("Book", "code", "unique", "shelf", "label"));
    if (this.schema.emit("library", columns, keys, "generated") == false) { return 1.0; }
    return 0.0;
  }
}
"""
CONSUMER = """import { BookWrites } from './generated/book-writes.nx';
import { BookRead } from './generated/book-read.nx';
class App {
  constructor(private books: BookWrites) {}

  run() {
    let book = new BookRead { id: 7, label: "B", notes: "", notes__null: false,
      keywords: new List<string> {}, keywords__null: true, shelf: 1, added: "2026-12-27" };
    let row = this.books.createInsert(book.label, book.shelf);
    if (row.added__present) { return 1.0; }
    let stamp = this.books.setInsert_added(row, book.added);
    if (stamp.added__present == false) { return 1.0; }
    let patch = this.books.createUpdate();
    if (patch.notes__present) { return 1.0; }
    let empty = this.books.clearUpdate_notes(patch);
    if (empty.notes__null == false) { return 1.0; }
    let items = new List<string> {};
    items.add("A");
    let full = this.books.setUpdate_keywords(empty, items);
    if (full.notes__null == false) { return 1.0; }
    console.log(stamp.label, full.keywords[0]);
    return 0.0;
  }
}
"""


def verify(sdk, root):
    driver = sdk / "bin/naxus-compiler"

    def run(*args, status=0):
        p = subprocess.run(args, text=True, cwd=root, capture_output=True, timeout=60)
        assert p.returncode == status, p
        return p.stdout + p.stderr

    entry = root / "main.nx"
    generated = root / "generated"
    generated.mkdir()
    for i, (old, new, message) in enumerate([
        ('"notes", "text"', '"label", "text"', "duplicate column"),
        ('"Shelf", "id", "CASCADE"', '"Shelf", "typo", "CASCADE"', "invalid reference"),
        ('"shelf_pk", "primary"', '"shelf_pk", "index"', "nonunique reference"),
        ('"shelf", "label"', '"shelf", "missing"', "unknown column"),
        ('"shelf", "label"', '"shelf", "label", "shelf"', "repeated column"),
        ('"shelf", "label"', '"shelf", "label", "label"', "repeated column"),
        ('"shelf", "label"', '"shelf", "", "label"', "missing second column"),
        ('"shelf", "label"', '"shelf", "label", "missing"', "unknown column"),
        ('"book_pk", "primary", "id", ""', '"book_pk", "primary", "id", "shelf", "notes"', "nullable primary key"),
        ('"label", "text", false, ""', '"label", "text", false, "1"', "unsupported default"),
        ('"location"', '"label"', "relation shadows column"),
        ('"Book", "id", "integer"', '"../Book", "id", "integer"', "invalid table"),
        ('"book_pk", "primary", "id"', '"book_pk", "primary", "notes"', "nullable primary key"),
    ]):
        assert SCHEMA.count(old) == 1
        entry.write_text(SCHEMA.replace(old, new))
        run(driver, "build", entry, sdk, f"bad{i}")
        assert message in run(root / f"bad{i}/naxus", status=1)
        assert not list(generated.iterdir())
    print(i + 1, "invalid catalogs rejected before output")
    entry.write_text(SCHEMA)
    run(driver, "build", entry, sdk, "generator")
    result = run(root / "generator/naxus")
    assert "unique|Book|code|shelf,label|btree|asc" in result
    assert "relation|placed|location|books" in result
    assert len(list(generated.iterdir())) == 8
    entry.write_text(CONSUMER)
    for mode, flags in [("debug", []), ("release", ["--release"])]:
        run(driver, "build", entry, sdk, mode, *flags)
        assert run(root / mode / "naxus") == "B\nA\n"
        ir = (root / mode / "main.ll").read_text()
        assert "PQconnect" not in ir and "PgSchema" not in ir
    for old, new, diagnostic in [
        ("book.label", "book.typo", "unknown field"),
        ("book.label, book.shelf", "book.label", "no matching overload"),
        ("stamp.label", "stamp.id", "unknown field"),
        ("clearUpdate_notes", "clearUpdate_label", "unresolved method"),
    ]:
        entry.write_text(CONSUMER.replace(old, new))
        assert diagnostic in run(driver, "compile", entry, sdk / "packages", "bad.ll", status=1)
        assert not (root / "bad.ll").exists()
    print("library: debug/release OK, 4 invalid consumers rejected before IR")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run with assertions enabled")
    with TemporaryDirectory() as tmp:
        verify(Path(sys.argv[1]).resolve(), Path(tmp).resolve())
