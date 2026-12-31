"""Exercise the shared compiler and unmodified workspace SDK on macOS."""
import argparse
from pathlib import Path
import re
import runpy
import shutil
import subprocess
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
EXAMPLES = HERE.parents[1] / "examples"
TEXT = "京都の日本語本文"
FILES = "import { Files } from '@naxus/io/files';\n"
TRANSFER = """import { Transfer } from './transfer.nx';
import { nx_io_open_text } from '@naxus/io/io-ffi';
"""
READ = 'let text = this.files.readText("input.txt");'
LOW = """let input = new Transfer { handle: nx_io_open_text("input.txt", 0) };
    let text = input.read();
    let status = input.finishRead();
    console.log(status);"""
PAIR = """
  choose(first: string, second: string): string {
    if (second == "") { return first; }
    return second;
  }
"""


def prepare(root, kind):
    for name in ("store", "store-desktop"):
        shutil.copytree(EXAMPLES / name, root / name, ignore=shutil.ignore_patterns("out", ".naxus"))
    demo = root / "store-desktop"
    if kind == "city":
        return demo
    feature = root / "store/features/search"
    source = feature / "search-component.nx"
    page = feature / "search.html"
    entry = demo / "main.nx"
    program = source.read_text()
    imports, inject, read = "", "", ""
    if kind in ("files", "utf16", "unused"):
        imports, inject, read = FILES, ", private files: Files", READ
    if kind == "utf16":
        imports += "import { TextEncoding } from '@naxus/io/text-encoding';\n"
        read = 'let text = this.files.readText("input.txt", TextEncoding.Utf16Le);'
    if kind == "transfer":
        imports, read = TRANSFER, LOW
        shutil.copyfile(EXAMPLES / "text-editor/transfer.nx", feature / "transfer.nx")
    if kind == "unused":
        program = program.replace("  clear():", '  unused(): string { return this.files.readText("absent"); }\n  clear():')
    elif read:
        page.write_text(page.read_text() + '<p>{{ body }}</p>\n')
        program = program.replace('  query: string', '  body: string = "";\n  query: string')
        # Closing must disconnect the child output before its hook runs,
        # and detach subscriptions before the final Store dispatch.
        child = feature / "search-input-component.nx"
        child.write_text(child.read_text().replace("  onInit():", """
  onDestroy(): void {
    console.log("detach-child");
    this.searched.emit("unexpected-output");
  }

  onInit():""").replace("this.count = n;", 'console.log("notify-child"); this.count = n;'))
        program = program.replace("  onInit():", """
  onDestroy(): void {
    console.log("detach-root");
    this.search("京都");
  }

  onInit():""")
        # An overload in front of the selected declaration must stay unreachable.
        program = program.replace("  clear():", PAIR + '  clear(dummy: int): void { console.log("wrong"); }\n  clear():')
        program = program.replace('this.search("");', f'''{read}
    this.body = this.choose("読込失敗", text);
    console.log(this.body);
    this.search(this.body);''')
    elif kind == "pair":
        program = program.replace("  clear():", PAIR + "  clear():")
        program = program.replace('this.search("");', 'this.search(this.choose("第一", "第二"));')
    program = program.replace("private store: Store<SearchState>", "private store: Store<SearchState>" + inject)
    source.write_text(imports + program)
    if kind in ("files", "transfer", "start"):
        entry.write_text(entry.read_text().replace("return this.desktop.open", 'console.log("start");\n    return this.desktop.open'))
    if read and kind != "unused":
        plain = root / "plain"
        plain.mkdir()
        if kind == "transfer":
            shutil.copyfile(feature / "transfer.nx", plain / "transfer.nx")
        ctor = "  constructor(private files: Files) {}" if kind != "transfer" else ""
        (plain / "main.nx").write_text(imports + "class App {\n" + ctor + PAIR + """
  run() {
    """ + read + """
    console.log(this.choose("読込失敗", text));
    return 0.0;
  }
}
""")
        (plain / "input.txt").write_text(TEXT, encoding="utf-16-le" if kind == "utf16" else "utf-8")
    return demo


def verify(root, sdk, kind):
    demo = prepare(root, kind)
    fixtures = runpy.run_path(str(HERE / "test-native-plan.py"))
    run, inputs = fixtures["run"], fixtures["inputs"]
    run(demo, "check", sdk=sdk)
    for profile, flags, suffix in [("debug", [], "_debug.a"), ("release", ["--release"], ".a")]:
        destination = root / profile
        direct = run(demo, "build", demo / "main.nx", sdk, destination, *flags, compiler=True, sdk=sdk)
        project = run(demo, "build", *flags, sdk=sdk)
        exe = demo / "out" / profile / "store-search"
        assert (destination / "naxus").read_bytes() == exe.read_bytes()
        # An ordinary Desktop target must not link the HTTP adapter.
        assert b"NSURLSession" not in exe.read_bytes()
        ir = (destination / "main.ll").read_text()
        assert "@DesktopApplication.mount$(" not in ir
        assert len(re.findall(r"define i32 @main\(", ir)) == 1
        assert ir.count("call i32 @ui_run(ptr @desktop_event)") == 1
        if kind in ("start", "files", "transfer"):
            assert b"start" in exe.read_bytes()
        assert "call void @SearchComponent.clear$(" in ir and "SearchComponent.clear$.int" not in ir
        assert ir.count("define internal void @SearchComponent.clear$(") == 1
        assert "call void @SearchInputComponent.change$.string(" in ir
        assert "call void @SearchComponent.search$.string(" in ir
        assert "call void @ui_emit(" in ir and "call void @ui_bind_output(" in ir
        assert "call void @ui_subscribe(" in ir and "call void @ui_detach(" in ir
        archive = str(sdk / "lib" / ("libnaxus_desktop" + suffix))
        expected = [str(sdk / "lib" / ("libnaxus_core" + suffix))]
        if (root / "plain").exists():
            plain = root / "plain"
            command = run(plain, "build", plain / "main.nx", sdk, plain / profile, *flags, compiler=True, sdk=sdk)
            expected = inputs(command)
            assert all("desktop" not in item for item in expected)
            assert any("libnaxus_host" in item for item in expected)
            assert subprocess.check_output([plain / profile / "naxus"], cwd=plain, text=True).splitlines()[-1] == TEXT
            providers = [Path(item).name for item in expected if item.endswith("_iconv.c")]
            if kind == "utf16":
                assert "call ptr @nx_io_open_selected(" in ir
                assert providers == ["naxus_utf16le_iconv.c"] and expected.count("-liconv") == 1
            else:
                assert "call ptr @nx_io_open_text(" in ir and "@nx_io_open_selected(" not in ir
                assert "-liconv" not in expected and not providers
            assert "call void @nx_io_close(" in ir and "call void @nx_io_release(" in ir
            assert ir.count("call void @drop.file(") >= 2
            assert "call void @SearchInputComponent.onDestroy$(" in ir
            assert "call void @SearchComponent.onDestroy$(" in ir
            assert "call void @naxus_string_free" in ir
            assert "call void @naxus_list_ptr_free" in ir
            assert "call void @ui_cancel(" in ir
            assert "call ptr @SearchComponent.choose$.string.string(" in ir
            if kind == "transfer":
                assert "call ptr @Transfer.read$(" in ir and "call i32 @Transfer.finishRead$(" in ir
            else:
                suffix = ".TextEncoding" if kind == "utf16" else ""
                assert f"call ptr @Files.readText$.string{suffix}(" in ir and "call void @drop.IoError(" in ir
        assert inputs(direct) == inputs(project) == expected + [archive], (inputs(direct), inputs(project), expected)
        print(kind, profile, "PASS", exe.stat().st_size, flush=True)


def lifecycle(root, sdk, kind):
    """Run the real application, including the failure path out of mount."""
    demo = prepare(root, kind)
    feature = root / "store/features/search"
    source = feature / "search-component.nx"
    program = source.read_text()
    ctor = "private store: Store<SearchState>"
    if kind == "files":
        # Catch only the first (missing) read. Leave clear() in the ordinary
        # button fixture unchanged so the event boundary is also exercised.
        for name in ("file-fallback.nx", "file-service.nx"):
            shutil.copyfile(EXAMPLES / "io/fallback" / name, feature / name)
        program = "import { FileService } from './file-service.nx';\n" + program
        program = program.replace(ctor, ctor + ", private service: FileService")
        program = program.replace(READ, 'let text = this.service.read("input.txt");')
        (demo / "default.txt").write_text("")
    else:
        program = FILES + program.replace(ctor, ctor + ", private files: Files")
    state = feature / "search-state.nx"
    state.write_text(state.read_text().replace("  @Selector()\n  keyword", """
  @Selector()
  current(model: SearchModel): City {
    return new City { id: 5, name: model.query };
  }

  @Selector()
  keyword"""))
    hook = "this.store.select(SearchState.count).subscribe(this, n => this.showCount(n));"
    source.write_text(program.replace(hook, hook + f"""
    this.clear();
    this.files.replaceText("input.txt", "{TEXT}");
    this.clear();
    let current = this.store.snapshot(SearchState.current);
    console.log(current.name);"""))
    child = feature / "search-input-component.nx"
    hook = "this.store.select(SearchState.count).subscribe(this, n => this.record(n));"
    # Fail after the child is attached. The normal event loop must destroy
    # both owners and propagate the failed mount to the native entry point.
    child.write_text(FILES + child.read_text().replace(ctor, ctor + ", private files: Files").replace(hook, hook + """
    console.log(this.value);
    this.change("京");
    this.report();
    console.log(this.files.readText("abort.txt"));
    console.log("unreachable");"""))
    run = runpy.run_path(str(HERE / "test-native-plan.py"))["run"]
    for profile, flags in [("debug", []), ("release", ["--release"])]:
        run(demo, "build", *flags, sdk=sdk)
        exe = demo / "out" / profile / "store-search"
        result = subprocess.run([exe], cwd=demo, text=True, capture_output=True, timeout=15)
        assert result.returncode == 1 and "native callback failed for event -1" in result.stderr, result
        lines = result.stdout.splitlines()
        expected = ["start", "", "1", "東京", "2", "京都", "3", "大阪", "3"]
        if kind == "transfer":
            expected.append("1")  # NotFound
        expected += ["読込失敗", "読込失敗", "0"]
        if kind == "transfer":
            expected.append("0")  # closed successfully
        # Read result, Store notification, owned struct snapshot, child input.
        expected += [TEXT, TEXT, TEXT, "notify-child", TEXT]
        expected += ["京", "1", "東京", "2", "京都", "2", "notify-child", "京", "2"]
        assert lines == expected + ["detach-child", "detach-root"], result
        assert (demo / "input.txt").read_text() == TEXT
        (demo / "input.txt").unlink()
        print(kind, profile, "lifecycle PASS", flush=True)


def startup(root, sdk):
    # Exercise the real program and AppKit adapter through configuration.
    # Replace only the final event loop in a separate test binary. This
    # also makes an unexpected open on an error path fail without any UI.
    demo = prepare(root, "city")
    main = demo / "main.nx"
    original = main.read_text()
    fixtures = runpy.run_path(str(HERE / "test-native-plan.py"))
    run, inputs = fixtures["run"], fixtures["inputs"]
    open_window = "return this.desktop.open();"

    def set_entry(lines):
        main.write_text(original.replace(open_window, lines))
        run(demo, "check", sdk=sdk)

    adapter = root / "window.m"
    adapter.write_text(r"""#import "naxus_macos_loop.h"
static void observe(id owner);
#define nx_mac_run(owner) observe(owner)
#import "naxus_desktop.m"
static void observe(id owner) {
    NXApplication *app = owner;
    NXWindowSize s = app.size;
    printf("%s|%d %d %d %d %d %d %d %d\n", app.title.UTF8String,
           s.width, s.height, s.minWidth, s.minHeight,
           s.maxWidth, s.maxHeight, s.resizable, s.fullscreen);
    app.status = 13;
}
""")
    obj = root / "window.o"
    subprocess.run(["/usr/bin/clang", "-fobjc-arc", "-fmodules",
                    f"-fmodules-cache-path={root / 'modules'}", "-I", sdk / "runtime",
                    "-c", adapter, "-o", obj], check=True, timeout=60)
    binary = root / "observed"

    def observe(name, code, output, *flags):
        dest = root / name
        result = run(demo, "build", main, sdk, dest, *flags, compiler=True, sdk=sdk)
        subprocess.run(["/usr/bin/clang", dest / "main.o", obj, *inputs(result), "-o", binary],
                       check=True, timeout=60)
        proc = subprocess.run([binary], cwd=demo, text=True, capture_output=True, timeout=5)
        assert (proc.returncode, proc.stdout, proc.stderr) == (code, output, ""), proc

    observe("standard", 13, "store-search|460 460 0 0 0 0 1 0\n")
    set_entry('return this.desktop.open({ title: "", width: null, minWidth: 800, maxHeight: 400 });')
    observe("clamped", 13, "|800 400 800 0 0 400 1 0\n")
    set_entry('let name = "文"; return this.desktop.open({ title: name + "書", '
              'minWidth: 720, maxWidth: 720, resizable: false });')
    observe("dynamic", 13, "文書|720 460 720 0 720 0 0 0\n")

    for resize in (False, True):
        for full in (False, True):
            options = ("width: 720, height: 490, minWidth: 520, minHeight: 490, "
                       "maxWidth: 820, maxHeight: 490, resizable: " + str(resize).lower() +
                       ", fullscreen: " + str(full).lower())
            set_entry("return this.desktop.open({ " + options + " });")
            observe(f"window-{resize}-{full}", 13,
                    f"store-search|720 490 520 490 820 490 {int(resize)} {int(full)}\n")
    for index, (options, expected) in enumerate((
        ('title: "文書"', "文書|460 460 0 0 0 0 1 0"),
        ("width: 720", "store-search|720 460 0 0 0 0 1 0"),
        ("height: 490", "store-search|460 490 0 0 0 0 1 0"),
        ("minHeight: 490, maxHeight: 490", "store-search|460 490 0 490 0 490 1 0"),
    )):
        set_entry("return this.desktop.open({ " + options + " });")
        observe(f"axis-{index}", 13, expected + "\n")

    # Keep an actual call behind a dynamic early exit.
    set_entry('console.log("before"); let answer = 7; if (answer > 0) { return 7.0; } ' + open_window)
    observe("early", 7, "before\n")
    for i, invalid in enumerate(("width: 0", "minHeight: 0", "minWidth: 7, maxWidth: 6",
                                 "minWidth: 800, width: 640", "height: 900, maxHeight: 899")):
        set_entry("return this.desktop.open({ " + invalid + " });")
        observe(f"invalid-{i}", 1, "")
    set_entry('return this.desktop.open({ title: "エディタ", width: 1200, height: 800, '
              'minWidth: 800, minHeight: 600, resizable: false, fullscreen: true });')
    observe("custom", 13, "エディタ|1200 800 800 600 0 0 0 1\n", "--release")

    for options in ("", "{}", "{ width: 7 }", "{ root: SearchComponent, root: SearchComponent }"):
        main.write_text(original.replace("{ root: SearchComponent }", options))
        for cmd in ("check", "build"):
            run(demo, cmd, error="DesktopApplication:", sdk=sdk)

    (demo / "startup.nx").write_text("""import { DesktopHost } from '@naxus/desktop/desktop-host';
class Startup {
  constructor(private host: DesktopHost) {}
  start(): double { return this.host.open({ minWidth: 800 }); }
}
""")
    for role in ("Cli", "Web", "Api"):
        decorator = "" if role == "Cli" else f"@{role}Application() "
        app = "" if not decorator else f"import {{ {role}Application }} from '@naxus/app';\n"
        for dep, module, method in (("Startup", "./startup.nx", "start"),
                                    ("DesktopHost", "@naxus/desktop/desktop-host", "open")):
            main.write_text(app + f"import {{ {dep} }} from '{module}';\n" + decorator +
                            "class App { constructor(private dep: " + dep + ") {} run() { return this.dep." +
                            method + "(); } }")
            path = role + (" -> ./startup.nx/Startup" if dep == "Startup" else "")
            diagnostic = "unavailable dependency " + path + " -> @naxus/desktop/desktop-host/DesktopHost"
            checked = run(demo, "check", error=diagnostic, sdk=sdk)
            built = run(demo, "build", error=diagnostic, sdk=sdk)
            assert checked.stdout == built.stdout and str(main) in checked.stdout, (checked, built)
    main.write_text("""import { DesktopApplication } from '@naxus/desktop/desktop-application';
import { SearchComponent } from '../store/features/search/search-component.nx';
class App { constructor(private ui: DesktopApplication) {}
  run() { this.ui.mount<SearchComponent>(); return 0.0; }
}
""")
    proc = subprocess.run([sdk / "bin/naxus", "check"], cwd=demo, capture_output=True, timeout=30)
    assert proc.returncode == 1 and b"desktop-application" in proc.stdout, proc
    print("Desktop entry, early exit, window options and direct/indirect application availability passed")


def main():
    if not __debug__:
        raise SystemExit("enable assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path)
    parser.add_argument("--keep", type=Path)
    parser.add_argument("--lifecycle", action="store_true", help="launch the AppKit failure and teardown cases")
    args = parser.parse_args()
    if args.keep:
        args.keep = args.keep.resolve()
    with TemporaryDirectory() as folder:
        startup((args.keep or Path(folder)) / "startup", args.sdk.resolve())
        for kind in ("city", "files", "transfer", "unused", "pair", "start", "utf16"):
            verify((args.keep or Path(folder)) / kind, args.sdk.resolve(), kind)
        if args.lifecycle:
            for kind in ("files", "transfer"):
                lifecycle((args.keep or Path(folder)) / ("lifecycle-" + kind), args.sdk.resolve(), kind)


if __name__ == "__main__":
    main()
