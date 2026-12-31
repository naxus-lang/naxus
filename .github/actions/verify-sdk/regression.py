"""Run the packaged SDK regression suite from the repository root."""
import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, replace
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Union


@dataclass(frozen=True)
class Check:
    name: str
    command: tuple
    cwd: str = "."
    requires: Union[str, tuple[str, ...]] = ""
    compile_slots: int = 0

    def dependencies(self):
        if isinstance(self.requires, tuple):
            return self.requires
        return (self.requires,) if self.requires else ()


def parser_checks(fixture, profiles=("release", "debug")):
    for profile in profiles:
        name = f"parser-{fixture}-{profile}"
        command = ("mise", "run", "check-parser-project", "--", "--fixture", fixture, "--profile", profile)
        if (fixture, profile) == ("workspace", "release"):
            for part in ("unit", "compiler-spec", "project-spec"):
                yield Check(f"{name}-{part}", (*command, "--part", part), compile_slots=1)
        else:
            yield Check(name, command, compile_slots=1)


def source_checks():
    # Only these checks can run with the reference compiler and backend
    # before the current compiler or its package exists.
    yield from parser_checks("legacy", ("release",))
    yield Check("test-compat", ("python3", "-B", "-m", "scripts.compatibility.test-compat"), "compiler")
    for suite in ("analysis", "integer", "layout", "public-condition", "retired-requires",
                  "navigation", "reference", "entry-navigation"):
        name = suite + "-structure"
        yield Check(name, ("python3", "-B", Path("compiler/scripts/bootstrap") / f"test-{name}.py"))


def checks(sdk, work):
    yield from candidate_checks(sdk, work)
    yield from source_checks()


def candidate_checks(sdk, work):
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
    builders = ("compiler", "editor", "daemon")
    for part in ("prepare", *builders, "verify"):
        requires = "generation-prepare" if part in builders else ""
        if part == "verify":
            requires = tuple("generation-" + name for name in builders)
        command = (*python, scripts / "test-generation.py", sdk, "--part", part, "--work", work / "generation")
        yield Check("generation-" + part, command, requires=requires, compile_slots=1)
    yield from parser_checks("workspace")
    yield from parser_checks("legacy", ("debug",))
    for part in ("driver", "tokens", "cases"):
        yield Check(f"check-self-hosting-{part}",
                    ("mise", "run", "check-self-hosting", "--", f"--{part}-only"), compile_slots=1)
    for name in ("check-examples", "check-architecture"):
        yield Check(name, ("mise", "run", name))

    def test(name, *args, tools=False, compile_slots=0):
        prefix = mise if tools else ()
        command = (*prefix, *python, scripts / f"test-{name}.py", *args)
        return Check(name, command, requires="build-comparison" if comparison in args else "",
                     compile_slots=compile_slots)

    yield test("text-storage", sdk, "--from-package", tools=True)
    yield test("strings", comparison)
    yield test("decimal", comparison, "--track", "--from-package", tools=True)
    yield test("integer-literals", sdk, comparison)
    yield test("struct-init", sdk, comparison)
    yield test("json-list-integers", sdk)
    yield test("layout-abi", sdk, tools=True)
    yield test("map", sdk, comparison, "--from-package", tools=True)
    yield test("layout-cli", sdk, tools=True)
    yield Check("auth-crypto", ("bash", scripts / "test-auth-crypto.sh", sdk))
    yield test("list-storage", sdk, tools=True)
    yield test("array-results", sdk)
    yield test("availability-diagnostics", sdk)
    yield test("workspace-navigation", sdk)
    yield test("overload-navigation", sdk)
    yield test("entry-navigation", sdk)
    for name in ("public-guarantees", "public-conditions", "public-condition-probe",
                 "resolved-calls", "public-modules", "native-requirements", "standalone",
                 "package-definitions", "http-responses"):
        yield test(name, sdk)
    for name in ("resolved-dependencies", "retired-requires", "js-structs", "js-enums"):
        yield test(name, comparison)
    yield test("expression-scope", sdk)
    yield test("resource-pool", sdk)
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


GROUPS = ("compiler", "comparison", "generation", "runtime", "web")


def group_for(check):
    # Only the compiler job receives the additional stage evidence.
    if check.name in ("survey-compat", "check-architecture", "check-examples"):
        return "compiler"
    if check.name == "build-comparison" or "build-comparison" in check.dependencies():
        return "comparison"
    if check.name == "parser-workspace-release-unit":
        return "generation"
    if check.name == "parser-workspace-debug":
        return "web"
    if check.name.startswith("parser-workspace-release-"):
        return "runtime"
    if check.name.startswith(("parser-legacy-", "check-self-hosting-")):
        return "compiler"
    if check.name.startswith("generation-") or check.name in (
            "entry-navigation", "workspace-navigation", "overload-navigation",
            "availability-diagnostics", "entry-diagnostics", "private-libraries"):
        return "generation"
    if check.command[0] == "mise" or check.name in (
            "array-results", "json-list-integers", "auth-crypto", "reactive", "expression-scope",
            "resource-pool", "native-plan-probe", "native-plan", "public-condition-probe"):
        return "runtime"
    return "web"


def group_workers(group):
    # Leave CPU and memory for both isolated installations on the SDK Mac.
    return 2 if group == "compiler" else 3


def group_checks(sdk, work, group):
    # Partition the same plan used locally, including future checks. A
    # missing producer must fail rather than silently skipping its consumers.
    plan = [check for check in candidate_checks(sdk, work) if group_for(check) == group]
    if group != "compiler":
        # Give the longest independent checks first pick of a free worker.
        # Producer dependencies still take precedence in verify().
        first = {
            "comparison": ("build-comparison", "decimal", "map", "web-screens", "integer-literals",
                           "strings", "retired-requires", "resolved-dependencies", "js-plan"),
            "runtime": ("public-condition-probe", "parser-workspace-release-compiler-spec", "list-storage",
                        "native-plan-probe", "text-storage"),
            "web": ("http-responses", "parser-workspace-debug", "public-get"),
            "generation": ("generation-prepare", "parser-workspace-release-unit", "generation-compiler"),
        }[group]
        plan.sort(key=lambda c: first.index(c.name) if c.name in first else len(first))
        # The workspace fixture needs only the extracted SDK. Run the same
        # script and arguments without rebuilding Cargo and LLVM on three Macs.
        for index, check in enumerate(plan):
            if check.name.startswith("parser-workspace-"):
                assert check.command[:4] == ("mise", "run", "check-parser-project", "--")
                command = ("env", f"NAXUS_VERIFY_SDK={sdk}", "python3", "-B",
                           "scripts/architecture/test-parser.py", *check.command[4:])
                plan[index] = replace(check, command=command, cwd="compiler")
        return plan
    # The other jobs can proceed with the Release stage 2 candidate.
    # Only the survey consumes the two stage 3 compilers.
    bootstrap = Check("bootstrap-stages", ("python3", "-B", "compiler/scripts/bootstrap/test-stages.py",
                                           "--resume"), compile_slots=1)
    for index, check in enumerate(plan):
        if check.name == "survey-compat":
            plan[index] = replace(check, requires=(*check.dependencies(), bootstrap.name))
    return [bootstrap, *plan]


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


def verify(plan, work, workers=10):
    pending = list(plan)
    if not pending or len({c.name for c in pending}) != len(pending):
        raise ValueError("empty or duplicate regression check")
    passed, failed, running = set(), [], {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while pending or running:
            # Leave room for shorter checks during the expensive compiler
            # builds. Count both survey workers against the same limits.
            free = workers - sum(max(1, c.compile_slots) for c, _ in running.values())
            builds = 5 - sum(c.compile_slots for c, _ in running.values())
            for check in pending.copy():
                if not free:
                    break
                slots = max(1, check.compile_slots)
                if slots > free or check.compile_slots > builds:
                    continue
                if not passed.issuperset(check.dependencies()):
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
        missing = ", ".join(dep for dep in check.dependencies() if dep not in passed)
        print(f"::error::{check.name} blocked by {missing}")
    if failed or pending:
        raise SystemExit(f"Failed: {failed}, blocked: {[c.name for c in pending]}")
    print(f"All {len(passed)} SDK regression checks passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    phase = parser.add_mutually_exclusive_group()
    phase.add_argument("--source-only", action="store_true")
    phase.add_argument("--candidate-only", action="store_true")
    phase.add_argument("--group", choices=GROUPS)
    parser.add_argument("sdk", nargs="?", type=Path)
    args = parser.parse_args()
    if args.source_only != (args.sdk is None):
        parser.error("provide an SDK unless running --source-only")
    with TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as folder:
        work = Path(folder)
        if args.source_only:
            verify(source_checks(), work, workers=2)
        elif args.group:
            verify(group_checks(args.sdk, work, args.group), work, workers=group_workers(args.group))
        else:
            plan = candidate_checks if args.candidate_only else checks
            verify(plan(args.sdk, work), work)
