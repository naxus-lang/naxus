"""Saved and versioned negative/positive pairs on the instrumented SDK."""
import os
import subprocess

from lsp_client import position, session


def cases():
    app = """import { Service } from './service.nx';
class App { constructor(private service: Service) {} run() { return 0.0; } }"""
    store = "class Store { private count: int; get(): int { return this.count; } }"
    suite = """import { Test, Expect } from '@naxus/test';
import { Store } from '@app/store';
class StoreTest { constructor(private store: Store) {}
  @Test() gets() { console.log("猫𠮷"); Expect.equal(this.store.|count|, 0); } }"""
    yield ("suite-private", "store.test.nx", {"store.nx": store}, suite,
           suite.replace("|count|", "get()"), "private field Store.count")
    loans = """class App { run() {
let x=1; let r=&x;
console.log("猫𠮷"); let w=|&|mut x; console.log(*r); return 0.0; } }"""
    yield ("loans", "main.nx", {}, loans,
           loans.replace("let w=|&|mut x; console.log(*r);", "console.log(*r); let w=&mut x;"),
           "conflicting borrow: r borrowed at 2:16")
    rx = """class App { run() { let s=new Subject<int>(); let o: Observable<int> = s;
console.log("猫𠮷"); o.|n|ext(1); return 0.0; } }"""
    yield ("observable", "main.nx", {}, rx, rx.replace("o.|n|ext", "s.next"),
           "Observable is read-only: next requires Subject")
    guard = """import { Allowed } from './allowed.nx';
@decorator() class Guard { constructor(label: string) {}
compose(subject: ClassRef) { subject.allowDependencies(Allowed); } }"""
    di = """import { Guard } from './guard.nx'; import { Store } from './store.nx';
import { Allowed } from './allowed.nx';
@Guard("猫𠮷") class Service { constructor(private source: |Store|) {} }"""
    yield ("di", "service.nx", {"main.nx": app, "guard.nx": guard,
           "store.nx": store, "allowed.nx": "class Allowed {}"}, di, di.replace("|Store|", "Allowed"),
           "DI: App -> Service -> Store is not allowed by @Guard.allowDependencies")
    method = """class Service { test(): void { console.log("猫𠮷"); |l|et x: int = "error"; } }"""
    yield ("imported", "service.nx", {"main.nx": app}, method,
           method.replace("|l|et", "let").replace('"error"', '1'),
           "initializer type mismatch: expected int, got string")
    generic = """class App {
add<T>(x:T):T { return x|+|x; }
run() { let n = this.add(1); let x = this.add(true); return 0.0; } }"""
    for name, call in (("inferred", "add(true)"), ("explicit", "add<boolean>(true)")):
        yield (name, "main.nx", {}, generic.replace("add(true)", call),
               generic.replace("|", "").replace("add(true)", "add(2)"),
               "unsupported expression + (called from {file}:3:43)")
    array = """class App { run() {
let a = [1]; let b = a.slice(0, 1);
console.log("猫𠮷"); a[0] |=| 2; console.log(b[0]); return 0.0; } }"""
    yield ("slice", "main.nx", {}, array,
           array.replace("a[0] |=| 2; console.log(b[0]);", "console.log(b[0]); a[0] = 2;"),
           "array borrowed by b at 2:18")
    service = "import { Tag } from './tag.nx';\n@|Tag|() class Service {}"
    yield ("warning", "service.nx", {"main.nx": app, "tag.nx": "@decorator() class Tag {}"},
           service, service.replace("@|Tag|() ", ""),
           "デコレータ `Tag` に compile-time handler が未登録のため、効果は適用されません", 2)
    row = """import { Row } from './row.nx';
class App { run() { let a = new Row { note: null }; let v = a.note;
console.log("猫𠮷"); |v| = a.note; return 0.0; } }"""
    for name, prefix in (("nullable-statement", ""), ("nullable-expression", "let x = ")):
        yield (name, "main.nx", {"row.nx": "struct Row { note?: string; }"},
               row.replace("|v|", prefix + "|v|"), row.replace("|v|", "let w"),
               "nullable 変数への再代入には未対応です")


def exercise(sdk, work, observe, name, filename, files, marked, good, reason, severity=1):
    root = work / name
    src = root / "src"
    src.mkdir(parents=True)
    (root / "naxus.toml").write_text('name="app"\nversion="1"\n[paths]\n"@app"="src"\n')
    for key, source in {"main.nx": "class App { run() { return 0.0; } }", **files}.items():
        (src / key).write_text(source)
    page = src / filename
    reason = reason.replace("{file}", str(page))
    prefix, token, suffix = marked.split("|")
    bad = prefix + token + suffix
    span = dict(start=position(prefix), end=position(prefix + token))
    error = [str(page), str(prefix.count("\n") + 1), str(len(prefix.split("\n")[-1]) + 1), reason]
    if len(token) > 1:
        error += ["span", str(len(token))]
    if severity == 2:
        error.append("warning")
    editor = sdk / "bin/naxus-editor"
    overlay = root / "overlay"

    def command(tool, args, text):
        p = subprocess.run([tool, *args], cwd=root, capture_output=True, text=True, timeout=30)
        rows = p.stdout.splitlines()
        while rows and rows[0] == "source":
            del rows[:2]
        assert p.returncode == int(text == bad and severity == 1) and rows == (error if text == bad else []), (name, p)

    for index, text in enumerate((good, bad, good)):
        page.write_text(text)
        args = ["check", page] if filename.endswith(".test.nx") else ["check"]
        observe(sdk, f"{name}/check/{index}", lambda: command(sdk / "bin/naxus", args, text))
    print(name, filename, span, reason, flush=True)
    for mode in ("off", "fresh", "reuse"):
        env = dict(os.environ, NAXUS_DAEMON=mode, NAXUS_ANALYZER=str(editor))
        with session(sdk / "bin/naxus-lsp", root, env=env) as client:
            previous = None
            for version, text in enumerate((good, bad, bad, good, good), 1):
                dirty = version in (2, 4)
                if not dirty:
                    page.write_text(text)
                overlay.write_text(text)
                args = ["editor", page, "diagnostics", "0"] + ([page, overlay] if dirty else [])
                label = f"{name}/{mode}/{version}"
                observe(sdk, label + "/editor", lambda: command(editor, args, text), route="editor")
                issues, pid, counts = observe(sdk, label + "/lsp", lambda: client.update(
                    page, version, text, opening=version == 1), route="editor" if mode == "off" else "worker")
                if previous:
                    assert (pid == previous) == (mode != "off"), label
                previous = pid
                if mode != "reuse" or version == 1:
                    assert counts["hit"] == 0
                elif version == 5:
                    assert counts["parse"] == int(filename.endswith(".test.nx")), label
                if text == bad:
                    issue, = issues
                    assert issue["severity"] == severity and issue["message"] == reason and issue["range"] == span, (label, issue)
                else:
                    assert issues == [], (label, issues)
                assert (page.read_text() != text) == dirty
            assert not any(n["diagnostics"] for n in client.notifications if n["uri"] != page.as_uri())


def verify(sdk, work, observe):
    for case in cases():
        exercise(sdk, work, observe, *case)
    # A completed loop cannot extend a loan. A later use on its back
    # edge must still conflict, even when the last textual use came first.
    root = work / "loans"
    page = root / "src/main.nx"
    loop = "for (let i=0; i<2; i=i+1) { console.log(*r); "
    source = "class App { run() { let x=1; let r=&x; " + loop
    for bad, tail in enumerate(("} let w=&mut x;", "let w=&mut x; }")):
        page.write_text(source + tail + " return 0.0; } }")
        result, _, _ = observe(sdk, f"loan-loop/check/{bad}", lambda: subprocess.run(
            [sdk / "bin/naxus", "check"], cwd=root, capture_output=True, text=True, timeout=30))
        assert result.returncode == bad, result
        assert ("conflicting borrow" in result.stdout) == bool(bad), result
