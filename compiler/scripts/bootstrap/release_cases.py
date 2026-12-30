"""Black-box release trials. Only the SDK builds, selects, verifies and publishes."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from publication_cases import OBSERVER, author, invoke, registered_files
from publication_fixture import approve


def exercise_releases(sdk, server):
    with TemporaryDirectory() as tmp:
        run_trials(sdk, Path(tmp).resolve(), server)


def run_trials(sdk, root, server):
    url = f"http://127.0.0.1:{server.server_port}"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, NAXUS_SDK=str(sdk),
               NAXUS_REGISTRY_URL=url, NAXUS_REGISTRY_TOKEN="test-only")
    server.data = {"/v1/id": b"team\n", "/v1/books/versions": b"", "/v1/bridge/versions": b""}
    server.requests.clear()
    mirror = root / "mirror"
    (mirror / "books").mkdir(parents=True)
    (mirror / ".naxus-registry").write_text("team\n")
    trust = root / "trust"
    trust.write_text("team/library\n")
    lib = root / "lib"
    book, added = author(lib, "src")
    manifest = lib / "naxus.toml"
    manifest.write_text('name="books"\n')
    (lib / ".gitignore").write_text(".naxus/\nout/\n")

    def git(*args, cwd=lib):
        return subprocess.check_output(["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=Fixture",
                                        "-c", "user.email=fixture@example.invalid", *args],
                                       cwd=cwd, env=env, text=True).strip()

    def commit(project=lib):
        sha = approve(project, url)[4]
        git("update-ref", "refs/remotes/origin/main", sha, cwd=project)
        return sha

    def cli(*args, cwd=lib, code=0, context=env):
        return invoke(sdk, cwd, *args, env=context, code=code)

    def request(sha, run="trial", dest=url):
        return ("publish", "--trial", dest, "--commit", sha, "--run", run, "--trust", trust)

    def plan(sha, base, version, *bump, cwd=lib):
        before = dict(server.data)
        output = cli(*request(sha), "--plan", *bump, cwd=cwd)
        approval = output.strip().splitlines()[-1].split()
        assert approval[:3] == ["--approve", base, version] and len(approval[3]) == 64, output
        assert before == server.data
        return (*approval, *bump)

    def inspect(version, run, sha, name="books"):
        index = server.data[f"/v1/{name}/{version}/files"].decode().splitlines()
        files = {leaf: server.data[f"/v1/{name}/blobs/{key}"] for key, leaf in (r.split() for r in index)}
        assert set(files) == {"naxus.toml", "naxus-package.json", name+".nxi", name+".nxi.inputs", name+".nxi.o"}
        body = files["naxus-package.json"]
        meta = json.loads(body)
        assert (meta["repository"], meta["name"], meta["version"], meta["commit"], meta["run"]) == (
            "team/library", name, version, sha, run)
        assert meta["compilerSha256"] == sha256((sdk / "bin/naxus-compiler").read_bytes()).hexdigest()
        assert meta["compiler"] == subprocess.check_output([sdk / "bin/naxus-compiler", "--version"], text=True).strip()
        assert meta["manifestSha256"] == sha256(files["naxus.toml"]).hexdigest()
        for key in ("definition", "receipt", "implementation"):
            assert meta[key+"Sha256"] == sha256(files[meta[key]]).hexdigest()
        receipt = files[meta["receipt"]].decode()
        assert meta["targetAbi"] in receipt and "runtime " + meta["runtime"] in receipt
        assert meta["build"].startswith("release ")
        return files

    def attest(sha, version, run, name="books", project=lib):
        # Simulate the separate provider of authenticated tag and run information.
        # Tags exist only in the temporary repository; the SDK cannot write them.
        files = inspect(version, run, sha, name)
        tag = "fixture-" + name + "-" + version.replace(".", "-")
        git("tag", tag, sha, cwd=project)
        assert git("rev-parse", tag+"^{commit}", cwd=project) == sha
        digest = sha256(files["naxus-package.json"]).hexdigest()
        with trust.open("a") as stream:
            stream.write(f"{name} {version} {tag} {sha} {run} {digest}\n")
        return files

    def publish(sha, base, version, run, *bump):
        approval = plan(sha, base, version, *bump)
        before = (manifest.read_bytes(), git("tag"), git("status", "--porcelain"))
        cli(*request(sha, run), *approval)
        assert before == (manifest.read_bytes(), git("tag"), git("status", "--porcelain"))
        assert not (lib / "naxus.lock").exists()
        return attest(sha, version, run)

    git("init", "-q")
    pin, replacement = "a"*40, "b"*40
    cli("publish", "--workflow", "main", code=2)
    cli("publish", "--workflow", pin)
    caller = lib / ".github/workflows/naxus-package.yml"
    original = caller.read_text()
    assert "workflow_dispatch:" in original and "push:" not in original and "contents: read" in original
    assert original.count("uses:") == 1 and "package.yml@" + pin in original
    cli("publish", "--workflow", replacement, code=1)
    cli("publish", "--workflow", replacement, "--replace", replacement, code=1)
    caller.write_text(original + "# custom\n")
    cli("publish", "--workflow", replacement, "--replace", pin, code=1)
    assert caller.read_text().endswith("# custom\n")
    caller.write_text(original)
    cli("publish", "--workflow", replacement, "--replace", pin)
    assert caller.read_text() == original.replace(pin, replacement)
    # Make publication_fixture's ownership check explicit for this temporary Git repo.
    (lib / ".git/naxus-fixture").touch()
    first = approve(lib, url)[4]
    cli(*request(first), "--plan", code=1)
    git("update-ref", "refs/remotes/origin/main", first)
    book.write_text(book.read_text().replace("42", "999"))
    cli(*request(first), "--plan", code=1)
    book.write_text(book.read_text().replace("999", "42"))
    initial = plan(first, "-", "0.1.0")
    hidden = lib / "out/trial"
    (hidden / "books").mkdir(parents=True)
    (hidden / ".naxus-registry").write_text("team\n")
    assert "outside author" in cli(*request(first, dest=hidden), *initial, code=1)
    assert not list((hidden / "books").iterdir())
    assert cli(*request(first, dest=mirror), "--plan").strip().splitlines()[-1].split() == list(initial)
    before = dict(server.data)
    check = (*request(first), "--verify", *initial[1:], "--auto")
    workflow = dict(env, NAXUS_TRIAL_REPOSITORY="team/library", NAXUS_TRIAL_FIXTURE=pin, NAXUS_TRIAL_FIXTURE_HEAD=pin)
    cli(*check, context=workflow)
    cli(*check, context=dict(workflow, NAXUS_TRIAL_REPOSITORY="team/other"), code=1)
    cli(*check, context=dict(workflow, NAXUS_TRIAL_FIXTURE_HEAD=replacement), code=1)
    cli(*check, context=dict(workflow, NAXUS_TRIAL_FIXTURE="main", NAXUS_TRIAL_FIXTURE_HEAD="main"), code=1)
    cli(*request(first), *initial, context=workflow, code=1)
    for index, wrong in ((1, "0.0.1"), (2, "2.0.0"), (3, "0"*64)):
        changed = (*initial[:index], wrong, *initial[index+1:])
        cli(*request(first), *changed, code=1)
    cli(*request("0"*40), *initial, code=1)
    assert server.data == before

    shadow = root / "shadow"
    (shadow / "bin").mkdir(parents=True)
    for name in ("runtime", "lib", "packages"):
        (shadow / name).symlink_to(sdk / name)
    shutil.copy(sdk / "bin/naxus-pm", shadow / "bin")
    observer = shadow / "bin/naxus-compiler"
    observer.write_text("#!" + sys.executable + "\n" + OBSERVER)
    observer.chmod(0o700)
    marker = root / "marker"
    context = dict(env, NAXUS_SDK=str(shadow), REAL_COMPILER=str(sdk / "bin/naxus-compiler"), MARKER=str(marker))
    for fault in ("save", "replay", "commit", "run", "invocation", "package", "version", "tree", "target",
                  "books.nxi", "books.nxi.o", "books.nxi.inputs", "interrupted", "proof", "extra"):
        cli(*request(first), *initial, code=1, context=dict(context, FAULT=fault))
        assert marker.read_text() == fault and server.data == before
    server.interrupt = "/v1/books/0.1.0/files"
    cli(*request(first), *initial, code=1)
    assert server.interrupt is None and not server.data["/v1/books/versions"]
    children = [subprocess.Popen([sdk / "bin/naxus", *request(first, run), *initial],
                                 cwd=lib, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                for run in ("attempt-a", "attempt-b")]
    logs = [p.communicate(timeout=60)[0] for p in children]
    assert sorted(p.returncode for p in children) == [0, 1], logs
    winner = ("attempt-a", "attempt-b")[[p.returncode for p in children].index(0)]
    cli(*request(first, winner, mirror), *initial)
    files = attest(first, "0.1.0", winner)
    assert registered_files(mirror, None, "0.1.0") == files
    cli(*request(first, winner, mirror), *initial, code=1)
    assert registered_files(mirror, None, "0.1.0") == files
    frozen = dict(server.data)
    cli(*request(first), *initial, code=1)
    assert server.data == frozen
    print("read-only workflow, approved commit, isolated outputs, two destinations, interruption and race passed")

    client = root / "client"
    (client / "src").mkdir(parents=True)
    (client / "src/main.nx").write_text("import { Reader } from 'books';\n"
        "class App { constructor(private r: Reader) {} run() { console.log(this.r.value()); return 0.0; } }\n")
    toml = client / "naxus.toml"
    toml.write_text('name="client"\nversion="1"\n')
    lock = client / "naxus.lock"
    source = ("--trial", url, "--trust", trust)
    authentic = trust.read_text()
    trust.write_text(authentic.replace(winner, "wrong-run"))
    cli("add", "books", "^0.1.0", *source, cwd=client, code=1)
    assert not lock.exists() and "books" not in toml.read_text()
    trust.write_text(authentic)
    cli("add", "books", "^0.1.0", *source, cwd=client)
    assert "books 0.1.0 " in lock.read_text() and "^0.1.0" in toml.read_text()
    installed = client / ".naxus/packages/books/0.1.0/naxus-package.json"
    assert installed.read_bytes() == files["naxus-package.json"] and not installed.stat().st_mode & 0o222
    assert not list((client / ".naxus/packages").rglob("*.nx"))
    assert cli("run", "--release", cwd=client).strip() == "42"
    prior = lock.read_bytes(), toml.read_bytes()
    reader = lib / "src/reader.nx"
    original = reader.read_text()
    reader.write_text(original.rstrip()[:-1] + " extra(): int { return 7; } }\n")
    book.write_text(book.read_text().replace("42", "43"))
    second = commit()
    previous = trust.read_text()
    trust.write_text(previous.splitlines()[0] + "\n")
    cli(*request(second), "--plan", "--major", code=1)
    trust.write_text(previous.replace("fixture-books-0-1-0", "missing-tag"))
    cli(*request(second), "--plan", "--major", code=1)
    trust.write_text(previous)
    api = mirror / "books/0.1.0/books.nxi"
    old_api = api.read_bytes()
    api.write_bytes(old_api + b"extra")
    cli(*request(second, dest=mirror), "--plan", "--major", code=1)
    api.write_bytes(old_api)
    plan(second, "0.1.0", "0.2.0", "--minor")
    compatible = publish(second, "0.1.0", "0.1.1", "compatible")
    authentic = trust.read_text()
    for old, invalid in [(second, first), ("team/library", "other/library"), ("team/library", "team/other"),
                         ("compatible", "wrong"), ("0.1.1", "0.1.2")]:
        trust.write_text(authentic.replace(old, invalid))
        cli("update", *source, cwd=client, code=1)
        assert prior == (lock.read_bytes(), toml.read_bytes())
    trust.write_text(authentic)
    target = "/v1/books/0.1.1/files"
    good = server.data[target]
    # Even a correctly transferred, attested document must agree with the
    # selected implementation, its receipt, repository, tag and invocation.
    metadata = compatible["naxus-package.json"]
    digest = sha256(metadata).hexdigest()
    for field in ("commit", "run", "targetAbi", "runtime", "resolved", "definitionSha256", "implementationSha256"):
        record = json.loads(metadata)
        record[field] = "wrong"
        changed = (json.dumps(record, separators=(",", ":")) + "\n").encode()
        key = sha256(changed).hexdigest()
        blob = "/v1/books/blobs/" + key
        server.data[blob] = changed
        server.data[target] = good.replace(digest.encode(), key.encode())
        trust.write_text(authentic.replace(digest, key))
        assert "invalid release evidence" in cli("update", *source, cwd=client, code=1)
        assert prior == (lock.read_bytes(), toml.read_bytes())
        del server.data[blob]
    trust.write_text(authentic)
    server.data[target] = good
    for filename in files:
        bad = good.replace(sha256(compatible[filename]).hexdigest().encode(), sha256(files[filename]).hexdigest().encode())
        if bad != good:
            server.data[target] = bad
            cli("update", *source, cwd=client, code=1)
            assert prior == (lock.read_bytes(), toml.read_bytes())
            server.data[target] = good
    assert cli("run", cwd=client).strip() == "42"
    assert "0.1.0 -> 0.1.1" in cli("outdated", *source, cwd=client)
    assert prior == (lock.read_bytes(), toml.read_bytes())
    cli("update", *source, cwd=client)
    assert "books 0.1.1 " in lock.read_text()
    assert cli("run", cwd=client).strip() == "43"
    current = lock.read_bytes(), toml.read_bytes()
    listing = server.data["/v1/books/versions"]
    server.data["/v1/books/versions"] = b"0.1.0\n"
    assert "incomplete release index" in cli("update", *source, cwd=client, code=1)
    assert current == (lock.read_bytes(), toml.read_bytes())
    cli("install", *source, cwd=client)
    assert current == (lock.read_bytes(), toml.read_bytes())
    server.data["/v1/books/versions"] = listing
    reader.write_text(original)
    third = commit()
    publish(third, "0.1.1", "0.2.0", "removed")
    stable = commit()
    publish(stable, "0.2.0", "1.0.0", "stable", "--major")
    reader.write_text(original.rstrip()[:-1] + " revision(): int { return 2; } }\n")
    minor = commit()
    publish(minor, "1.0.0", "1.1.0", "minor")
    reader.write_text(original)
    major = commit()
    cli(*request(major), "--plan", "--minor", code=1)
    publish(major, "1.1.0", "2.0.0", "major")
    git("switch", "--detach", "-q", minor)
    book.write_text(book.read_text().replace("43", "44"))
    maintenance = commit()
    publish(maintenance, "1.1.0", "1.1.1", "maintenance")
    print("first, compatible, incompatible, explicit, maintenance and consumer pin protection passed")

    git("switch", "--detach", "-q", minor)
    book.write_text(book.read_text().replace("43", "45"))
    competing = commit()
    assert "release version conflict" in cli(*request(competing), "--plan", code=1)
    git("switch", "--detach", "-q", maintenance)

    git("merge", "-q", "--no-ff", "-m", "merge", major)
    merged = git("rev-parse", "HEAD")
    git("update-ref", "refs/remotes/origin/main", merged)
    assert "ambiguous" in cli(*request(merged), "--plan", code=1)
    git("switch", "--detach", "-q", maintenance)
    before = dict(server.data)
    added.write_text(book.read_text())
    broken = commit()
    cli(*request(broken), "--plan", code=1)
    added.unlink()
    # Same package and API, no external library table. Inspect the checked
    # implementation even when the consumer will never call this export.
    original_book = book.read_text()
    ffi = book.with_name("system-ffi.nx")
    ffi.write_text('extern "C" function getpid(): CInt;')
    book.write_text("import { getpid } from './system-ffi.nx';\n"
                    "class Book { value(): int { return int(getpid()); } }")
    direct = commit()
    diagnostic = cli(*request(direct), "--plan", code=1)
    assert "public package cannot contain external calls" in diagnostic and "system-ffi.nx" in diagnostic, diagnostic
    assert server.data == before
    ffi.unlink()
    book.write_text("import { Sha256 } from '@naxus/io/sha256';\n"
                    "class Book { constructor(private sha: Sha256) {} value(): int { return this.sha.text('test').length(); } }")
    standard = commit()
    assert "--approve" in cli(*request(standard), "--plan")
    assert server.data == before
    book.write_text(original_book)
    plain = manifest.read_text()
    for rule in ('windows=["vendor/unused.lib"]', 'default=["-lpq"]'):
        manifest.write_text(plain + '[libraries]\n' + rule + '\n')
        rejected = commit()
        assert "public package cannot contain external libraries" in cli(*request(rejected), "--plan", code=1)
        assert before == server.data
    manifest.write_text(plain)
    manifest.write_text(manifest.read_text() + '[target.native]\nsrc="src"\n[target.js]\nsrc="js"\n')
    unsupported = commit()
    assert "all package targets" in cli(*request(unsupported), "--plan", "--major", code=1)
    assert before == server.data
    assert not (lib / "naxus.lock").exists()
    assert not (lib / ".naxus").exists()
    assert cli("run", "--release", cwd=client).strip() == "43"
    print("ambiguous merge, failed rebuild, missing target and no author writeback passed")

    # A new author has a committed lock but no cache in its checkout.
    bridge = root / "bridge"
    (bridge / "src").mkdir(parents=True)
    (bridge / "naxus.toml").write_text('name="bridge"\nversion="9.8.7"\n[dependencies]\nbooks="0.1.1"\n')
    (bridge / "src/main.nx").write_text("import { Module } from '@naxus/app';\n"
        "import { Reader } from 'books';\n@Module({ exports: [Reader] }) class Bridge {}\n")
    cli("install", *source, cwd=bridge)
    cache = bridge / ".naxus"
    cache.rename(root / "detached-cache")
    original_lock = (bridge / "naxus.lock").read_bytes()
    bridge_manifest = bridge / "naxus.toml"
    normal = bridge_manifest.read_text()
    # A regular dependency must resolve to the requested version from this
    # release registry. A development-only dependency stays outside that graph.
    bridge_manifest.write_text(normal.replace('books="0.1.1"', 'books="9.9.9"'))
    missing_version = commit(bridge)
    cli(*request(missing_version), "--plan", cwd=bridge, code=1)
    assert not server.data["/v1/bridge/versions"]
    bridge_manifest.write_text(normal + '[dev-dependencies]\nchecks="9.9.9"\n')
    head = commit(bridge)
    approval = plan(head, "-", "0.1.0", cwd=bridge)
    saved = trust.read_text()
    trust.write_text(saved.replace("compatible", "wrong-run"))
    cli(*request(head), *approval, cwd=bridge, code=1)
    assert not server.data["/v1/bridge/versions"]
    trust.write_text(saved)
    cli(*request(head, "pinned"), *approval, cwd=bridge)
    material = attest(head, "0.1.0", "pinned", "bridge", bridge)
    record = json.loads(material["naxus-package.json"])
    assert 'version="9.8.7"' in (bridge / "naxus.toml").read_text()
    assert 'version="0.1.0"' in material["naxus.toml"].decode()
    assert "checks" not in record["dependencies"] and "checks" not in record["resolved"]
    assert "books 0.1.1" in record["dependencies"] and "books 0.1.1" in record["resolved"]
    assert not cache.exists() and (bridge / "naxus.lock").read_bytes() == original_lock
    fresh = root / "fresh"
    (fresh / "src").mkdir(parents=True)
    (fresh / "naxus.toml").write_text('name="demo"\nversion="1"\n')
    (fresh / "src/main.nx").write_text((client / "src/main.nx").read_text().replace("'books'", "'bridge'"))
    lib.rename(root / "detached-author")
    bridge.rename(root / "detached-bridge")
    cli("add", "bridge", "0.1.0", *source, cwd=fresh)
    assert cli("run", "--release", cwd=fresh).strip() == "43"
    assert not list((fresh / ".naxus/packages").rglob("*.nx"))
    print("committed normal dependency, transitive pin, source-free restore and execution passed")
