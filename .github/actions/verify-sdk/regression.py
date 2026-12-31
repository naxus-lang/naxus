"""Run the packaged SDK regression suite from the repository root."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic


@dataclass(frozen=True)
class Check:
    name: str
    command: tuple
    cwd: str = "."
    requires: str = ""
    compile_slots: int = 0


def checks(sdk, work):
    # Start long checks and the only producer early. The SDK was extracted
    # and verified by package-mise. Each consumer uses its own test project.
    comparison = work / "comparison"
    scripts = Path("compiler/scripts/bootstrap")
    python = ("python3", "-B")
    mise = ("mise", "exec", "--")
    yield Check("build-comparison", (*python, scripts / "build-comparison.py", sdk, comparison),
                compile_slots=1)
    yield Check("survey-compat", ("mise", "run", "survey-compat", "--", work / "compat.json",
                                  "--jobs", "2"), compile_slots=2)
    for fixture in ("legacy", "workspace"):
        for profile in ("release", "debug"):
            yield Check(f"parser-{fixture}-{profile}",
                        ("mise", "run", "check-parser-project", "--", "--fixture", fixture,
                         "--profile", profile), compile_slots=1)
    yield Check("check-self-hosting", ("mise", "run", "check-self-hosting"), compile_slots=1)
    for name in ("check-examples", "check-architecture"):
        yield Check(name, ("mise", "run", name))
    yield Check("test-compat", (*python, "-m", "scripts.compatibility.test-compat"), "compiler")

    def test(name, *args, tools=False, compile_slots=0):
        prefix = mise if tools else ()
        command = (*prefix, *python, scripts / f"test-{name}.py", *args)
        return Check(name, command, requires="build-comparison" if comparison in args else "",
                     compile_slots=compile_slots)

    yield test("analysis-structure")
    yield test("generation", sdk, compile_slots=1)
    yield test("text-storage", sdk, "--from-package", tools=True)
    yield test("strings", comparison)
    yield test("decimal", comparison, "--track", "--from-package", tools=True)
    yield test("integer-structure")
    yield test("integer-literals", sdk, comparison)
    yield test("struct-init", sdk, comparison)
    yield test("json-list-integers", sdk)
    yield test("layout-structure")
    yield test("layout-abi", sdk, tools=True)
    yield test("map", sdk, comparison, "--from-package", tools=True)
    yield test("layout-cli", sdk, tools=True)
    yield Check("auth-crypto", ("bash", scripts / "test-auth-crypto.sh", sdk))
    yield test("list-storage", sdk, tools=True)
    yield test("array-results", sdk)
    yield test("public-condition-structure")
    yield test("retired-requires-structure")
    yield test("availability-diagnostics", sdk)
    yield test("navigation-structure")
    yield test("workspace-navigation", sdk)
    yield test("reference-structure")
    yield test("overload-navigation", sdk)
    yield test("entry-navigation-structure")
    yield test("entry-navigation", sdk)
    for name in ("public-guarantees", "public-conditions", "public-condition-probe",
                 "resolved-calls", "public-modules", "native-requirements", "standalone",
                 "package-definitions", "http-responses"):
        yield test(name, sdk)
    for name in ("resolved-dependencies", "retired-requires", "js-structs", "js-enums"):
        yield test(name, comparison)
    yield test("expression-scope", sdk)
    yield test("reactive", sdk)
    yield test("static-web", sdk)
    yield test("public-get", sdk)
    yield test("native-plan", sdk)
    yield test("module-libraries", sdk, "--coff", tools=True)
    yield test("private-libraries", sdk)
    yield test("tailwind", sdk, "--reject-only")
    yield test("native-plan-probe", sdk)
    yield test("js-plan", comparison)
    yield test("web-screens", sdk, "--comparison", comparison)
    yield test("web-assembly", sdk)
    yield test("web-styles", sdk)
    yield test("web-rendering", sdk)
    yield test("api-controllers", sdk)
    yield test("outbound", sdk)
    yield test("entry-diagnostics", sdk)


def run(check, log):
    start = monotonic()
    # Keep socket paths short on macOS. Never change the process-wide cwd or env.
    with TemporaryDirectory(dir=Path("/tmp").resolve()) as tmp, log.open("wb") as output:
        try:
            status = subprocess.run(check.command, cwd=check.cwd, env=dict(os.environ, TMPDIR=tmp),
                                    stdout=output, stderr=subprocess.STDOUT).returncode
        except OSError as error:
            output.write(f"Could not start {check.name}: {error}\n".encode())
            status = 1
    return status, monotonic() - start


def verify(plan, work, workers=5):
    pending = list(plan)
    if not pending or len({c.name for c in pending}) != len(pending):
        raise ValueError("empty or duplicate regression check")
    passed, failed, running = set(), [], {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while pending or running:
            # Leave room for shorter checks during the expensive compiler
            # builds. Count both survey workers against the same limits.
            free = workers - sum(max(1, c.compile_slots) for c, _ in running.values())
            builds = 3 - sum(c.compile_slots for c, _ in running.values())
            for check in pending.copy():
                if not free:
                    break
                slots = max(1, check.compile_slots)
                if slots > free or check.compile_slots > builds:
                    continue
                if check.requires and check.requires not in passed:
                    continue
                pending.remove(check)
                free -= slots
                builds -= check.compile_slots
                print(f"Starting {check.name}", flush=True)
                log = work / f"{check.name}.log"
                running[pool.submit(run, check, log)] = check, log
            if not running:
                break
            done, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in done:
                check, log = running.pop(future)
                status, seconds = future.result()
                print(f"::group::{check.name} ({seconds:.2f}s, exit {status})")
                with log.open(errors="replace") as output:
                    for line in output:
                        print(line, end="")
                print("\n::endgroup::", flush=True)
                if status:
                    failed.append(check.name)
                    print(f"::error::{check.name} exited with {status}", flush=True)
                else:
                    passed.add(check.name)
    for check in pending:
        print(f"::error::{check.name} blocked by {check.requires}")
    if failed or pending:
        raise SystemExit(f"Failed: {failed}, blocked: {[c.name for c in pending]}")
    print(f"All {len(passed)} SDK regression checks passed")


if __name__ == "__main__":
    with TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as folder:
        work = Path(folder)
        verify(checks(Path(sys.argv[1]), work), work)
